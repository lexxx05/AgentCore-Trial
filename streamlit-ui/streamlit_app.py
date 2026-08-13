"""Streamlit chat UI for the Returns & Refunds Assistant.

Authenticates administrators against the workshop Cognito user pool, then
proxies chat messages to the deployed AgentCore Runtime agent.
"""

import base64
import hashlib
import hmac
import json
import uuid
from pathlib import Path

import boto3
import streamlit as st
from botocore.config import Config

REGION = "us-west-2"

# Fail fast instead of hanging on botocore's 60s default timeouts -- a slow
# or blocked network call should surface as a quick, visible error rather
# than making the UI look unresponsive for up to a minute.
_BOTO_CONFIG = Config(connect_timeout=10, read_timeout=15, retries={"max_attempts": 2})

# --- Load config from the existing project config files (no hardcoded IDs) ---

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_cognito_config() -> dict:
    """Read the Cognito User Pool ID and App Client ID from cognito_config.json."""
    with open(_REPO_ROOT / "cognito_config.json") as f:
        return json.load(f)


def _load_agent_runtime_arn() -> str:
    """Read the deployed AgentCore Runtime ARN from the agentcore CLI's deployed state."""
    with open(_REPO_ROOT / "AgentCoreProject/agentcore/.cli/deployed-state.json") as f:
        deployed_state = json.load(f)
    return deployed_state["targets"]["default"]["resources"]["runtimes"]["CustomerAssistantAgent"]["runtimeArn"]


COGNITO_CONFIG = _load_cognito_config()
USER_POOL_ID = COGNITO_CONFIG["user_pool_id"]
CLIENT_ID = COGNITO_CONFIG["client_id"]
CLIENT_SECRET = COGNITO_CONFIG["client_secret"]
AGENT_RUNTIME_ARN = _load_agent_runtime_arn()

WELCOME_MESSAGE = (
    "Hello! I'm your Returns & Refunds Assistant. I can help you look up orders, "
    "check return eligibility, calculate refunds and answer policy questions. "
    "How can I help you today?"
)

# Convenience defaults for the workshop login form only -- not something you'd
# ship in a real app, but it saves re-typing credentials during the lab.
DEFAULT_EMAIL = "administrator@example.com"
DEFAULT_PASSWORD = "Workshop1!"

@st.cache_resource
def _get_cognito_client():
    # Cached across reruns -- Streamlit reruns this whole script on every
    # interaction, and rebuilding a boto3 client (parses service models) on
    # each rerun adds needless latency to every button click.
    return boto3.client("cognito-idp", region_name=REGION, config=_BOTO_CONFIG)


@st.cache_resource
def _get_agentcore_client():
    return boto3.client("bedrock-agentcore", region_name=REGION, config=_BOTO_CONFIG)


cognito_client = _get_cognito_client()
agentcore_client = _get_agentcore_client()


def _secret_hash(username: str) -> str:
    """Compute the Cognito SECRET_HASH required for app clients that have a secret.

    Formula: Base64(HMAC_SHA256(client_secret, username + client_id))
    """
    message = (username + CLIENT_ID).encode("utf-8")
    digest = hmac.new(CLIENT_SECRET.encode("utf-8"), message, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def _init_session_state() -> None:
    if "authenticated" not in st.session_state:
        st.session_state.authenticated = False
    if "messages" not in st.session_state:
        st.session_state.messages = [{"role": "assistant", "content": WELCOME_MESSAGE}]
    if "session_id" not in st.session_state:
        # One session_id per browser session, reused across messages, so the
        # agent's memory (short-term conversation + long-term preferences)
        # stays consistent across turns.
        st.session_state.session_id = str(uuid.uuid4())


def _login(email: str, password: str) -> None:
    """Authenticate with Cognito's USER_PASSWORD_AUTH flow, handling the first-login challenge."""
    try:
        response = cognito_client.initiate_auth(
            ClientId=CLIENT_ID,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={
                "USERNAME": email,
                "PASSWORD": password,
                "SECRET_HASH": _secret_hash(email),
            },
        )
    except cognito_client.exceptions.NotAuthorizedException:
        st.session_state.login_error = "Incorrect email or password."
        return
    except cognito_client.exceptions.UserNotFoundException:
        st.session_state.login_error = "No user found with that email."
        return
    except Exception as e:
        st.session_state.login_error = f"Login failed: {e}"
        return

    if response.get("ChallengeName") == "NEW_PASSWORD_REQUIRED":
        # First-time login with a temporary password: stash what we need to
        # respond to the challenge, then show the "Set New Password" form.
        st.session_state.new_password_challenge = {
            "email": email,
            "session": response["Session"],
        }
        return

    st.session_state.pop("login_error", None)
    _store_tokens(response["AuthenticationResult"], email)


def _respond_to_new_password_challenge(email: str, new_password: str, challenge_session: str) -> None:
    try:
        response = cognito_client.respond_to_auth_challenge(
            ClientId=CLIENT_ID,
            ChallengeName="NEW_PASSWORD_REQUIRED",
            Session=challenge_session,
            ChallengeResponses={
                "USERNAME": email,
                "NEW_PASSWORD": new_password,
                "SECRET_HASH": _secret_hash(email),
            },
        )
    except cognito_client.exceptions.InvalidPasswordException:
        # Store the error in session_state (not st.error() directly) since
        # the caller triggers st.rerun() right after this returns, which
        # would otherwise wipe an inline st.error() before it's ever shown.
        st.session_state.new_password_error = (
            "Password doesn't meet the policy: at least 8 characters, with "
            "uppercase, lowercase, a number, and a symbol."
        )
        return
    except cognito_client.exceptions.NotAuthorizedException:
        # The challenge Session token expires a few minutes after the initial
        # login attempt. Drop it so the user sees a fresh login form instead
        # of being stuck retrying against a dead session.
        st.session_state.pop("new_password_challenge", None)
        st.session_state.login_error = "That session expired. Please log in again to set your new password."
        return
    except Exception as e:
        st.session_state.new_password_error = f"Failed to set new password: {e}"
        return

    st.session_state.pop("new_password_challenge", None)
    st.session_state.pop("new_password_error", None)
    _store_tokens(response["AuthenticationResult"], email)


def _store_tokens(auth_result: dict, email: str) -> None:
    st.session_state.authenticated = True
    st.session_state.email = email
    # actor_id is the part of the email before "@", used to scope the agent's
    # long-term memory (preferences) to this administrator.
    st.session_state.actor_id = email.split("@")[0]
    st.session_state.access_token = auth_result["AccessToken"]
    st.session_state.id_token = auth_result["IdToken"]
    st.session_state.refresh_token = auth_result.get("RefreshToken")


def _logout() -> None:
    for key in (
        "authenticated", "email", "actor_id", "access_token", "id_token", "refresh_token",
        "messages", "login_error", "new_password_error", "new_password_challenge",
    ):
        st.session_state.pop(key, None)
    st.rerun()


def _render_login_form() -> None:
    st.title("Returns & Refunds Assistant")

    challenge = st.session_state.get("new_password_challenge")
    if challenge:
        st.subheader("Set New Password")
        st.info("First-time login: please set a new password.")
        if st.session_state.get("new_password_error"):
            st.error(st.session_state.new_password_error)
        with st.form("new_password_form"):
            new_password = st.text_input("New password", type="password")
            submitted = st.form_submit_button("Set Password")
        if submitted:
            with st.spinner("Setting new password..."):
                _respond_to_new_password_challenge(challenge["email"], new_password, challenge["session"])
            st.rerun()
        return

    st.subheader("Log in")
    if st.session_state.get("login_error"):
        st.error(st.session_state.login_error)
    with st.form("login_form"):
        email = st.text_input("Email", value=DEFAULT_EMAIL)
        password = st.text_input("Password", value=DEFAULT_PASSWORD, type="password")
        submitted = st.form_submit_button("Log in")
    if submitted:
        with st.spinner("Logging in..."):
            _login(email, password)
        st.rerun()


def _parse_stream_chunk(chunk: str) -> str:
    """Parse one streamed chunk into displayable text.

    Each chunk is first tried as JSON. The agent's entrypoint yields raw
    Bedrock Converse stream events (e.g. {"event": {"contentBlockDelta":
    {"delta": {"text": "..."}}}}), so a parsed dict has its text delta
    extracted; other event types (message/tool-use markers) contribute no
    visible text. If the parsed value is a plain string, it's returned as-is
    (already unwrapped, no extra quotes). If the chunk isn't JSON at all, it
    is returned unchanged.
    """
    try:
        parsed = json.loads(chunk)
    except (json.JSONDecodeError, TypeError):
        return chunk

    if isinstance(parsed, str):
        return parsed
    if isinstance(parsed, dict):
        delta = parsed.get("event", {}).get("contentBlockDelta", {}).get("delta", {})
        return delta.get("text", "")
    return ""


def _invoke_agent(prompt: str) -> str:
    """Invoke the deployed AgentCore Runtime agent and return its full text response."""
    payload = json.dumps({"prompt": prompt}).encode("utf-8")

    try:
        response = agentcore_client.invoke_agent_runtime(
            agentRuntimeArn=AGENT_RUNTIME_ARN,
            runtimeSessionId=st.session_state.session_id,
            runtimeUserId=st.session_state.actor_id,
            payload=payload,
            qualifier="DEFAULT",
        )
    except agentcore_client.exceptions.ResourceNotFoundException:
        return "Sorry, I couldn't reach the assistant (agent runtime not found). Please try again later."
    except agentcore_client.exceptions.AccessDeniedException:
        return "Sorry, I don't have permission to reach the assistant right now."
    except agentcore_client.exceptions.ThrottlingException:
        return "The assistant is busy right now. Please try again in a moment."
    except Exception as e:
        return f"Sorry, something went wrong while contacting the assistant: {e}"

    content_type = response.get("contentType", "")
    chunks = []
    try:
        if "text/event-stream" in content_type:
            for line in response["response"].iter_lines(chunk_size=10):
                if not line:
                    continue
                line = line.decode("utf-8")
                if line.startswith("data: "):
                    chunks.append(_parse_stream_chunk(line[len("data: "):]))
        else:
            for chunk in response.get("response", []):
                chunks.append(_parse_stream_chunk(chunk.decode("utf-8")))
    except Exception as e:
        return f"Sorry, the connection to the assistant was interrupted: {e}"

    return "".join(chunks) if chunks else "Sorry, I didn't get a response. Please try again."


def _render_chat() -> None:
    st.title("Returns & Refunds Assistant")

    with st.sidebar:
        st.write(f"**User:** {st.session_state.email}")
        st.write(f"**Session ID:** {st.session_state.session_id}")
        if st.button("Log out"):
            _logout()

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])

    prompt = st.chat_input("Ask about an order, refund, or return policy...")
    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                answer = _invoke_agent(prompt)
            st.markdown(answer)
        st.session_state.messages.append({"role": "assistant", "content": answer})


def main() -> None:
    st.set_page_config(page_title="Returns & Refunds Assistant")
    _init_session_state()

    if not st.session_state.authenticated:
        _render_login_form()
    else:
        _render_chat()


if __name__ == "__main__":
    main()
