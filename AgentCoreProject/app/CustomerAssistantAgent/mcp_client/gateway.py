"""MCP client for the AgentCore Gateway, with cached/auto-refreshing OAuth tokens.

The gateway fronts two Lambda targets (data-lookup, policy-retrieval) and
exposes their tools over MCP. Strands' MCPClient discovers those tools
automatically when connected, so we don't hand-write @tool wrappers for them
here -- we just need to authenticate.
"""

import os
import threading
import time
from typing import Optional

import requests
from mcp.client.streamable_http import streamablehttp_client
from strands.tools.mcp.mcp_client import MCPClient

# All gateway auth config comes from env vars (see agentcore.json envVars),
# never hardcoded, so this module works the same locally (.env.local) and
# once deployed.
GATEWAY_URL = os.environ.get("GATEWAY_URL")
GATEWAY_CLIENT_ID = os.environ.get("GATEWAY_CLIENT_ID")
GATEWAY_CLIENT_SECRET = os.environ.get("GATEWAY_CLIENT_SECRET")
GATEWAY_TOKEN_ENDPOINT = os.environ.get("GATEWAY_TOKEN_ENDPOINT")
GATEWAY_SCOPE = os.environ.get("GATEWAY_SCOPE")

# Refresh this many seconds before the token's actual expiry, so a
# request in flight never gets rejected mid-call for using a stale token.
_TOKEN_REFRESH_MARGIN_SECONDS = 60

# A lock plus module-level cache is enough here: one agent process serves many
# sessions, but they all share the same gateway app client, so the token only
# needs to be fetched/refreshed once and reused across sessions.
_token_lock = threading.Lock()
_cached_access_token: Optional[str] = None
_cached_token_expiry_monotonic: float = 0.0


def _fetch_access_token() -> tuple[str, int]:
    """Request a new access token from Cognito using the client_credentials grant."""
    response = requests.post(
        GATEWAY_TOKEN_ENDPOINT,
        auth=(GATEWAY_CLIENT_ID, GATEWAY_CLIENT_SECRET),
        data={"grant_type": "client_credentials", "scope": GATEWAY_SCOPE},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
    )
    response.raise_for_status()
    payload = response.json()
    return payload["access_token"], payload["expires_in"]


def get_gateway_access_token() -> str:
    """Return a cached access token, transparently fetching/refreshing it as needed."""
    global _cached_access_token, _cached_token_expiry_monotonic
    with _token_lock:
        if _cached_access_token is None or time.monotonic() >= _cached_token_expiry_monotonic:
            access_token, expires_in = _fetch_access_token()
            _cached_access_token = access_token
            _cached_token_expiry_monotonic = time.monotonic() + expires_in - _TOKEN_REFRESH_MARGIN_SECONDS
        return _cached_access_token


def _create_gateway_transport():
    """Build a streamable HTTP transport carrying a fresh bearer token.

    MCPClient calls this callable each time it (re)connects, so a refreshed
    token is picked up automatically on reconnect without extra wiring.
    """
    access_token = get_gateway_access_token()
    return streamablehttp_client(
        GATEWAY_URL,
        headers={"Authorization": f"Bearer {access_token}"},
    )


def get_gateway_mcp_client() -> Optional[MCPClient]:
    """Return an MCP client for the AgentCore Gateway, or None if gateway env vars aren't set."""
    if not all([GATEWAY_URL, GATEWAY_CLIENT_ID, GATEWAY_CLIENT_SECRET, GATEWAY_TOKEN_ENDPOINT, GATEWAY_SCOPE]):
        return None
    return MCPClient(_create_gateway_transport)
