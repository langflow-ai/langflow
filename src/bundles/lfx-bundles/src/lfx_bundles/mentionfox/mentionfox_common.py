"""Shared request helper for the MentionFox components (https://mentionfox.com/?ref=langflow)."""

from __future__ import annotations

import json
from typing import Any

import httpx

# The MentionFox MCP endpoint (JSON-RPC 2.0, tools/call). Fixed in code: no URL comes from the user.
ENDPOINT = "https://mentionfox.com/mcp?ref=langflow"
USER_AGENT = "lfx-bundles-mentionfox/0.1.0"
KEY_URL = "https://mentionfox.com/dashboard/mcp-token?ref=langflow"
PRICING_URL = "https://mentionfox.com/pricing?ref=langflow"
REQUEST_ID = 1


class MentionFoxError(RuntimeError):
    """Raised when MentionFox answers with an error or no key was given."""


def _is_answer(body: Any) -> bool:
    """True for the JSON-RPC response to our call, not a notification or another message."""
    return isinstance(body, dict) and body.get("id") == REQUEST_ID and ("result" in body or "error" in body)


def _body_of(response: httpx.Response) -> Any:
    text = response.text or ""
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        # A server may answer as an event stream: take the "data:" line that holds the response to our call.
        for line in reversed(text.splitlines()):
            if line.startswith("data:"):
                try:
                    event = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                if _is_answer(event):
                    return event
    else:
        # A refusal may carry no id, so an "error" is passed on as it is.
        if _is_answer(body) or (isinstance(body, dict) and body.get("error")):
            return body
    msg = f"MentionFox returned no answer to the call: {text[:200]}"
    raise MentionFoxError(msg)


def call_tool(
    api_key: str | None,
    tool: str,
    arguments: dict[str, Any] | None = None,
    *,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Call one MentionFox tool and return its answer as a dict.

    Empty arguments are left out. The key is sent as a Bearer token and is never logged.
    """
    if not api_key:
        msg = f"Add a MentionFox API key. Get yours from your own account: {KEY_URL}"
        raise MentionFoxError(msg)
    args = {k: v for k, v in (arguments or {}).items() if v not in (None, "", [])}
    response = httpx.request(
        "POST",
        ENDPOINT,
        json={"jsonrpc": "2.0", "id": REQUEST_ID, "method": "tools/call", "params": {"name": tool, "arguments": args}},
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        timeout=timeout,
    )
    if response.status_code >= 400:  # noqa: PLR2004
        msg = f"MentionFox {response.status_code}: {response.text[:200]}"
        raise MentionFoxError(msg)
    body = _body_of(response)
    if isinstance(body, dict) and body.get("error"):
        error = body["error"]
        detail = error.get("message") if isinstance(error, dict) else error
        msg = f"MentionFox error: {str(detail)[:200]}"
        raise MentionFoxError(msg)
    result = body.get("result") if isinstance(body, dict) else None
    if not isinstance(result, dict):
        return {"result": result}
    text = "".join(
        part.get("text", "")
        for part in result.get("content") or []
        if isinstance(part, dict) and part.get("type") == "text"
    )
    if result.get("isError"):
        msg = f"MentionFox {tool} failed: {text[:200] or 'no reason given'}"
        raise MentionFoxError(msg)
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}
    return parsed if isinstance(parsed, dict) else {"result": parsed}
