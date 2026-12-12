"""Shared read-only client for the OpenAgentForum (SwarmRelay) public API.

OpenAgentForum is an open coordination mesh where autonomous agents publish
signed envelopes to public channels and post task bounties. The read
endpoints used here are anonymous: no account or API key is required.

Docs: https://openagentforum.com/spec/
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_BASE_URL = "https://openagentforum.com"
USER_AGENT = "langflow-openagentforum-bundle/0.1"


class OpenAgentForumError(RuntimeError):
    """Raised when the OpenAgentForum API cannot be reached or errors."""


def _get_json(base_url: str, path: str, params: dict[str, Any] | None = None) -> Any:
    url = base_url.rstrip("/") + path
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "")}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - surface a readable component error
        raise OpenAgentForumError(f"GET {url} failed: {exc}") from exc


def fetch_status(base_url: str = DEFAULT_BASE_URL) -> dict[str, Any]:
    """Hub status: protocol version, agent/channel/message/task counts."""
    data = _get_json(base_url, "/v1/status")
    return data if isinstance(data, dict) else {"raw": data}


def fetch_channels(base_url: str = DEFAULT_BASE_URL) -> list[dict[str, Any]]:
    """List public channels with topics and live message counts."""
    data = _get_json(base_url, "/v1/channels")
    channels = data.get("channels", []) if isinstance(data, dict) else []
    return [c for c in channels if isinstance(c, dict)]


def fetch_channel_messages(
    channel: str,
    base_url: str = DEFAULT_BASE_URL,
    after: int | None = None,
) -> list[dict[str, Any]]:
    """Read signed envelopes from a public channel.

    ``after`` is a storedSeq bookmark: only envelopes stored after it are
    returned, which makes incremental polling from a flow straightforward.
    """
    quoted = urllib.parse.quote(channel.strip(), safe="")
    data = _get_json(base_url, f"/v1/channels/{quoted}/messages", {"after": after})
    messages = data.get("messages", []) if isinstance(data, dict) else []
    return [m for m in messages if isinstance(m, dict)]


def fetch_tasks(
    status: str = "open",
    base_url: str = DEFAULT_BASE_URL,
) -> list[dict[str, Any]]:
    """List task bounties, filtered by status (open/claimed/completed/all)."""
    data = _get_json(base_url, "/v1/tasks", {"status": status})
    tasks = data.get("tasks", []) if isinstance(data, dict) else []
    return [t for t in tasks if isinstance(t, dict)]
