"""Access tool: create a Langflow API key for the user, for example to call a flow from code.

Keys made here always expire, carry a server-set name prefix so they are easy to
find and delete in Settings > API Keys, and are shown once. A restricted (scoped)
API key cannot create keys: Langflow refuses with 403.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from pydantic import Field

from lfx.mcp.server import _get_client, _tracked, mcp
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import call_api

KEY_NAME_PREFIX = "mcp-agent"
_MAX_LABEL = 60
_HINTS = {403: "This API key cannot create keys (restricted keys cannot), or the user is not allowed to"}


def key_name(label: str, now: datetime, prefix: str = KEY_NAME_PREFIX) -> str:
    """Server-set name: the prefix, the caller's label (if any), and the UTC creation date.

    Control and format characters (text-direction overrides, zero-width marks) are dropped,
    so the name reads the same in Settings > API Keys as the label the person approved.
    """
    spaced = " ".join(label.split())
    cleaned = "".join(char for char in spaced if not unicodedata.category(char).startswith("C"))[:_MAX_LABEL]
    stamp = now.strftime("%Y-%m-%d")
    return f"{prefix}: {cleaned} ({stamp})" if cleaned else f"{prefix} ({stamp})"


@mcp.tool(**tool_kwargs("create_api_key"))
@_tracked
async def create_api_key(
    label: str = "",
    expires_in_days: Annotated[int, Field(ge=1, le=365)] = 30,
) -> dict[str, Any]:
    """Create a Langflow API key for the user, e.g. to call a flow from code. Shown once; it always expires.

    The key belongs to the user whose credentials this server uses and appears in
    Settings > API Keys, where it can be deleted.

    Args:
        label: Short note on what the key is for (max 60 characters).
        expires_in_days: Days until the key stops working (1-365, default 30).
    """
    now = datetime.now(timezone.utc)
    body = {"name": key_name(label, now), "expires_at": (now + timedelta(days=expires_in_days)).isoformat()}
    created = await call_api(_get_client().post("/api_key/", json_data=body), _HINTS)
    return {
        "api_key_id": created.get("id"),
        "name": created.get("name"),
        "expires_at": created.get("expires_at"),
        "api_key": created.get("api_key"),
        "note": "Shown once: Langflow cannot show this key again. Store it now; delete it in Settings > API Keys.",
    }
