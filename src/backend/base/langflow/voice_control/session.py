"""Pick the user's voice model and open a GPT-Live session for the browser."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from lfx.base.models.unified_models import get_all_variables_for_provider
from lfx.base.models.unified_models.credentials import model_status_contains, parse_model_status_key
from lfx.base.models.voice_account import newest_voice_first
from lfx.base.models.voice_constants import VOICE_MODEL_TYPE, VOICE_MODELS_DETAILED
from lfx.base.models.voice_provider import resolve_voice_endpoint
from lfx.log.logger import logger

from langflow.voice_control.prompts import ACTION_INSTRUCTIONS, VOICE_INSTRUCTIONS, screen_context

if TYPE_CHECKING:
    from uuid import UUID

    from lfx.services.model_provider_policy import ModelProviderPolicySnapshot

_SESSION_TIMEOUT_S = 20.0
# Silence for this long puts the session in standby, billed at the lower rate, until the person speaks.
_IDLE_TIMEOUT_S = 30


@dataclass(frozen=True)
class VoiceModel:
    provider: str
    name: str


class VoiceSessionError(Exception):
    """A voice session could not start; ``code`` tells the browser which message to show."""

    def __init__(self, code: str, status_code: int):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


def pick_voice_model(
    enabled: set[str], disabled: set[str], provider_policy: ModelProviderPolicySnapshot
) -> VoiceModel | None:
    """The newest voice model the user turned on and policy lets them use."""
    provider = "OpenAI"
    turned_on = {
        name
        for owner, name, kind in map(parse_model_status_key, enabled)
        if (owner, kind) == (provider, VOICE_MODEL_TYPE)
    }
    for name in newest_voice_first(turned_on | {row["name"] for row in VOICE_MODELS_DETAILED}):
        if (
            model_status_contains(enabled, provider, name, model_type=VOICE_MODEL_TYPE)
            and not model_status_contains(disabled, provider, name, model_type=VOICE_MODEL_TYPE)
            and provider_policy.allows(provider)
            and provider_policy.allows_model(provider, name, model_type=VOICE_MODEL_TYPE)
        ):
            return VoiceModel(provider, name)
    return None


async def provider_variables(user_id: UUID, provider: str) -> dict[str, str]:
    return await asyncio.to_thread(get_all_variables_for_provider, user_id, provider)


def session_config(
    voice_model: str,
    action_model: str | None,
    tools: list[dict[str, Any]],
    context: dict[str, Any],
    history: list[tuple[str, str]],
) -> dict[str, Any]:
    """``action_model`` runs at the voice provider; None leaves the actions to the browser and this server."""
    delegation: dict[str, Any] = {"type": "client"}
    if action_model:
        delegation = {
            "type": "responses",
            "responses": {
                "model": action_model,
                "instructions": f"{ACTION_INSTRUCTIONS}\n\n{screen_context(context)}",
                "reasoning": {"effort": "low"},
                "service_tier": "priority",
                "parallel_tool_calls": True,
                "tool_choice": "auto",
                "tools": tools,
            },
        }
    return {
        "model": voice_model,
        "instructions": VOICE_INSTRUCTIONS,
        "input": [
            {
                "type": "message",
                "role": role,
                "content": [{"type": "output_text" if role == "assistant" else "input_text", "text": text}],
            }
            for role, text in history
        ],
        "speech_eagerness": "high",
        "idle_timeout_s": _IDLE_TIMEOUT_S,
        "delegation": delegation,
    }


_CODE_BY_STATUS = {
    httpx.codes.UNAUTHORIZED: "key_refused",
    httpx.codes.FORBIDDEN: "no_access",
    httpx.codes.NOT_FOUND: "no_access",
    httpx.codes.TOO_MANY_REQUESTS: "rate_limited",
}


async def open_session(variables: dict[str, str], session: dict[str, Any], sdp: str) -> dict[str, str]:
    """Exchange the browser's WebRTC offer for an answer. The API key never leaves the server."""
    try:
        endpoint = await asyncio.to_thread(resolve_voice_endpoint, variables)
    except ValueError as exc:
        await logger.awarning("Voice session refused before the provider call: %s", exc)
        code = "endpoint_refused"
        raise VoiceSessionError(code, httpx.codes.BAD_REQUEST) from exc
    options: dict[str, Any] = {**endpoint.async_client_kwargs, "timeout": _SESSION_TIMEOUT_S}
    try:
        async with httpx.AsyncClient(**options) as client:
            response = await client.post(
                f"{endpoint.base_url}/live/sessions",
                headers=endpoint.headers,
                json={"session": session, "transport": {"type": "webrtc", "sdp": sdp}},
            )
    except httpx.HTTPError as exc:
        await logger.awarning("Could not reach the voice provider: %s", type(exc).__name__)
        code = "unreachable"
        raise VoiceSessionError(code, httpx.codes.BAD_GATEWAY) from exc
    if response.is_error:
        # The body can echo request content, so only the status and the provider's error code are logged.
        await logger.awarning("The voice provider refused a session: HTTP %s %s", response.status_code, _code(response))
        raise VoiceSessionError(_CODE_BY_STATUS.get(response.status_code, "refused"), httpx.codes.BAD_GATEWAY)
    try:
        body = response.json()
        answer = {"session_id": body["session"]["id"], "sdp": body["transport"]["sdp"]}
    except (ValueError, KeyError, TypeError) as exc:
        code = "refused"
        raise VoiceSessionError(code, httpx.codes.BAD_GATEWAY) from exc
    if not all(isinstance(value, str) for value in answer.values()):
        code = "refused"
        raise VoiceSessionError(code, httpx.codes.BAD_GATEWAY)
    return answer


def _code(response: httpx.Response) -> str:
    try:
        error = response.json().get("error") or {}
        return str(error.get("code") or error.get("type") or "")[:100]
    except (ValueError, AttributeError):
        return ""
