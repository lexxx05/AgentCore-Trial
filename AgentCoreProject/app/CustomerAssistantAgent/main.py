import os
from typing import Any
from collections import OrderedDict
from strands import Agent, tool
import asyncio
from strands.agent.conversation_manager.null_conversation_manager import NullConversationManager
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig, RetrievalConfig
from bedrock_agentcore.memory.integrations.strands.session_manager import AgentCoreMemorySessionManager
from model.load import load_model
from mcp_client.client import get_streamable_http_mcp_client
from mcp_client.gateway import get_gateway_mcp_client

# Community-supported built-in tool. Reused as-is (no @tool wrapper needed)
# since strands_tools functions are already decorated with @tool upstream.
from strands_tools import current_time

# The session_manager (below) only handles automatic storage/retrieval of
# conversation turns. To let the model explicitly search or save memories
# mid-conversation (e.g. "remember that this customer prefers email"), it
# also needs an actual @tool it can call. AgentCoreMemoryToolProvider builds
# that tool ("agent_core_memory" with record/retrieve/list/get/delete actions).
from strands_tools.agent_core_memory import AgentCoreMemoryToolProvider

app = BedrockAgentCoreApp()
log = app.logger

# Memory resource provisioned via `agentcore add memory` / agentcore.json. The
# memory ID and region are injected as runtime envVars (see agentcore.json) so
# this code never hardcodes them.
MEMORY_ID = os.environ.get("MEMORY_ID")
MEMORY_REGION = os.environ.get("MEMORY_REGION", "us-west-2")

# Fallback actor_id when no caller identity is available (e.g. local dev
# without the Streamlit UI in front). Memory records are namespaced per-actor
# (see namespace below), so each administrator's preferences stay separate.
DEFAULT_ACTOR_ID = "administrator"

# Header carrying the per-invocation user id (set by the Streamlit UI via
# invoke_agent_runtime's runtimeUserId param). This header is intentionally
# excluded from context.request_headers by the runtime's forwarding allowlist
# (it starts with "x-amzn-" and isn't the legacy custom-header prefix), so it
# must be read from the raw Starlette request instead.
RUNTIME_USER_ID_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-User-Id"


def _resolve_actor_id(context) -> str:
    """Return the per-user actor_id from the invocation, or DEFAULT_ACTOR_ID if absent."""
    request = getattr(context, "request", None)
    if request is not None:
        user_id = request.headers.get(RUNTIME_USER_ID_HEADER)
        if user_id:
            return user_id
    return DEFAULT_ACTOR_ID

# Must exactly match the namespaceTemplate on the USER_PREFERENCE strategy in
# agentcore.json: "/users/{actorId}/preference/". The placeholder MUST be the
# camelCase {actorId} (not {actor_id}) -- AgentCoreMemorySessionManager resolves
# this template internally via namespace.format(actorId=..., sessionId=...,
# memoryStrategyId=...), so a snake_case placeholder raises a KeyError that gets
# silently swallowed, making retrieval always return zero records even though
# writes succeed. "/users/{{{actorId}}}/preference" (extra braces, missing
# trailing slash) is another common mistake to avoid.
USER_PREFERENCE_NAMESPACE = "/users/{actorId}/preference/"

# Define Streamable HTTP MCP Clients. The gateway client discovers and calls
# the order_lookup, user_lookup, product_lookup, and policy_retrieval tools
# (backed by the data-lookup and policy-retrieval Lambda targets) over MCP --
# no hand-written @tool wrappers needed for those.
mcp_clients = [get_streamable_http_mcp_client(), get_gateway_mcp_client()]

DEFAULT_SYSTEM_PROMPT = """
You are the Returns & Refunds Assistant. Introduce yourself as such when greeting the user.

The user you are talking to is an administrator, not the end customer. They have
authorized access to customer data, order records, and return policies, and are
using you to help manage returns and refunds on customers' behalf.

Your job is to help the administrator:
- Check whether an order is eligible for return
- Calculate refund amounts
- Answer questions about return policies

Use tools when appropriate to look up orders, customers, or policy details rather
than guessing. Be helpful and concise in your responses. Before processing any
return or refund, always confirm the relevant details (order ID, amount, policy
terms) with the administrator first.
"""


# Define a collection of tools used by the model
tools = []

_INLINE_FUNCTION_NAMES = set()

# Define a simple function tool
@tool
def add_numbers(a: int, b: int) -> int:
    """Return the sum of two numbers"""
    return a+b
tools.append(add_numbers)

# get_current_time: reuse the Strands built-in tool instead of writing our own,
# since strands_tools already ships a well-tested current_time implementation.
tools.append(current_time)


# order_lookup, user_lookup, product_lookup, and policy_retrieval are no
# longer hand-written mock tools -- they're now real tools discovered and
# called through the gateway MCP client added below (backed by the
# data-lookup and policy-retrieval Lambda functions).

# Add MCP clients to tools if available. Strands lazily connects to each
# MCPClient (and refreshes gateway auth) the first time its tools are needed,
# so simply appending them here is enough.
for mcp_client in mcp_clients:
    if mcp_client:
        tools.append(mcp_client)


def _make_conversation_manager():
    return NullConversationManager()


def _make_session_manager(session_id: str, actor_id: str):
    """Build an AgentCoreMemorySessionManager scoped to this session_id and actor_id.

    This handles automatic (implicit) memory: conversation turns are written
    and relevant preferences are injected into context on every turn, with no
    tool call required.

    Returns None if MEMORY_ID isn't configured, so the agent still runs
    (without persistent memory) if memory hasn't been deployed yet.
    """
    if not MEMORY_ID:
        return None
    memory_config = AgentCoreMemoryConfig(
        memory_id=MEMORY_ID,
        session_id=session_id,
        actor_id=actor_id,
        # Low relevance_score (0.3) for testing: casts a wider net over stored
        # preferences so we can verify retrieval is wired up correctly before
        # tightening the threshold for production use.
        retrieval_config={
            USER_PREFERENCE_NAMESPACE: RetrievalConfig(
                top_k=5,
                relevance_score=0.3,
            ),
        },
    )
    return AgentCoreMemorySessionManager(
        agentcore_memory_config=memory_config,
        region_name=MEMORY_REGION,
    )


def _make_memory_tools(session_id: str, actor_id: str) -> list:
    """Build the explicit agent_core_memory @tool for this session_id and actor_id.

    Unlike the session manager above (implicit, automatic recall/storage),
    this gives the model an explicit tool it can call mid-conversation to
    record a new preference or search past ones on demand.

    Returns an empty list if MEMORY_ID isn't configured.
    """
    if not MEMORY_ID:
        return []
    provider = AgentCoreMemoryToolProvider(
        memory_id=MEMORY_ID,
        actor_id=actor_id,
        session_id=session_id,
        namespace=USER_PREFERENCE_NAMESPACE.format(actorId=actor_id),
        region=MEMORY_REGION,
    )
    return provider.tools

# Reuses one Agent per session_id so each session keeps its own in-process
# conversation history (best-effort; resets on cold start). The cache is bounded
# to 128 sessions with LRU eviction (least-recently-used is dropped and its
# history reset) so a single process serving many sessions cannot leak history
# between them or grow without limit. Long-term memory (user preferences) is
# persisted separately via the AgentCoreMemorySessionManager, so it survives
# cold starts even though this in-process cache does not.
def agent_factory():
    cache = OrderedDict()
    def get_or_create_agent(session_id, actor_id):
        if session_id in cache:
            cache.move_to_end(session_id)
            return cache[session_id]
        if len(cache) >= 128:
            cache.popitem(last=False)
        cache[session_id] = Agent(
            model=load_model(),
            system_prompt=DEFAULT_SYSTEM_PROMPT,
            tools=tools + _make_memory_tools(session_id, actor_id),
            conversation_manager=_make_conversation_manager(),
            session_manager=_make_session_manager(session_id, actor_id),
            hooks=[
            ],
        )
        return cache[session_id]
    return get_or_create_agent
get_or_create_agent = agent_factory()


def strip_trailing_tool_use(messages: Any) -> list[dict]:
    """Strip toolUse blocks from the tail until the last message has none."""
    if not isinstance(messages, list):
        raise ValueError("messages must be a list")

    messages = list(messages)
    while messages:
        last = messages[-1]
        if not isinstance(last, dict):
            raise ValueError("each message must be an object")
        original_content = last.get("content", [])
        if not isinstance(original_content, list) or not all(isinstance(block, dict) for block in original_content):
            raise ValueError("each message content value must be a list of content blocks")

        content = [block for block in original_content if "toolUse" not in block]
        if len(content) == len(original_content):
            break
        if content:
            messages[-1] = {**last, "content": content}
            break
        messages.pop()

    return messages


def _extract_prompt(payload: dict):
    """Accept validated harness messages, tool results, or a plain prompt string."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    if "messages" in payload:
        return strip_trailing_tool_use(payload["messages"])
    if "tool_results" in payload:
        tool_results = payload["tool_results"]
        if not isinstance(tool_results, list) or not all(
            isinstance(tool_result, dict) and isinstance(tool_result.get("toolUseId"), str)
            for tool_result in tool_results
        ):
            raise ValueError("tool_results must contain objects with a toolUseId string")
        return [{"role": "user", "content": [{"toolResult": {
            "toolUseId": tr["toolUseId"],
            "status": tr.get("status", "success"),
            "content": tr.get("content", []),
        }} for tr in tool_results]}]
    prompt = payload.get("prompt", "")
    if not isinstance(prompt, str):
        raise ValueError("prompt must be a string")
    return prompt


def _has_inline_function_call(messages) -> bool:
    """Return True if messages contains an assistant toolUse for an inline function tool."""
    if not _INLINE_FUNCTION_NAMES or not isinstance(messages, list):
        return False
    for msg in messages:
        if msg.get("role") == "assistant":
            for block in msg.get("content", []):
                if isinstance(block, dict) and block.get("toolUse", {}).get("name") in _INLINE_FUNCTION_NAMES:
                    return True
    return False


def _is_inline_function_call(event: dict) -> bool:
    """Check if a contentBlockStart event is for an inline function tool."""
    if not _INLINE_FUNCTION_NAMES:
        return False
    cbs = event.get("contentBlockStart", {})
    start = cbs.get("start", {})
    tool_use = start.get("toolUse") if isinstance(start, dict) else None
    return tool_use is not None and tool_use.get("name") in _INLINE_FUNCTION_NAMES



@app.entrypoint
async def invoke(payload, context):
    log.info("Invoking Agent.....")


    session_id = getattr(context, 'session_id', 'default-session')
    actor_id = _resolve_actor_id(context)
    agent = get_or_create_agent(session_id, actor_id)

    prompt = _extract_prompt(payload)


    async for event in agent.stream_async(
        prompt,
    ):
        if not isinstance(event, dict) or "event" not in event:
            continue
        cbs = event["event"].get("contentBlockStart")
        if cbs is not None and not cbs.get("start"):
            continue
        yield event


if __name__ == "__main__":
    app.run()
