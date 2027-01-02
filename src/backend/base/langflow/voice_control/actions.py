"""Decide the assistant's next step with a language model of any provider.

The voice provider runs its own models inside the voice session. For any other model the browser
asks here for each step, runs the tools, and comes back with their results.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Literal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from lfx.base.models.unified_models import get_language_model_options, get_llm
from lfx.base.models.voice_account import is_action_model_edition
from lfx.log.logger import logger
from pydantic import BaseModel, Field, ValidationError

from langflow.voice_control.prompts import ACTION_INSTRUCTIONS, TRANSCRIPT_INSTRUCTIONS, screen_context

if TYPE_CHECKING:
    from uuid import UUID

    from lfx.services.model_provider_policy import ModelProviderPolicySnapshot

_STEP_TIMEOUT_S = 60.0
_MAX_TOKENS = 4096
_KEPT_FIELDS = {"content", "additional_kwargs", "response_metadata", "tool_calls", "invalid_tool_calls", "id"}
MAX_TEXT_CHARS = 40_000


@dataclass(frozen=True)
class ActionModel:
    provider: str
    name: str
    icon: str = field(default="Bot", compare=False)


class SpokenItem(BaseModel):
    role: Literal["user"]
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)


class ReplyItem(BaseModel):
    """An earlier step of the model, returned as it was: some providers sign parts of it."""

    role: Literal["assistant"]
    message: dict[str, Any]


class ResultItem(BaseModel):
    role: Literal["tool"]
    call_id: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=64)
    output: str = Field(max_length=MAX_TEXT_CHARS)


ActionItem = Annotated[SpokenItem | ReplyItem | ResultItem, Field(discriminator="role")]


class ActionCall(BaseModel):
    call_id: str
    name: str
    arguments: str


class ActionStep(BaseModel):
    """What the model decided: tools to run now, or the words that end the work."""

    text: str
    calls: list[ActionCall]
    message: dict[str, Any]


class ActionModelError(Exception):
    """The chosen model could not answer."""


async def other_action_models(user_id: UUID, policy: ModelProviderPolicySnapshot) -> list[ActionModel]:
    """The language models the person turned on, of every provider, that can call tools."""
    options = await asyncio.to_thread(
        get_language_model_options, user_id, filters={"tool_calling": True}, provider_policy=policy
    )
    return [
        ActionModel(option["provider"], option["name"], option["icon"])
        for option in options
        if not is_action_model_edition(option["name"])
    ]


def _message(item: SpokenItem | ReplyItem | ResultItem) -> BaseMessage:
    if isinstance(item, SpokenItem):
        return HumanMessage(item.text)
    if isinstance(item, ResultItem):
        return ToolMessage(item.output, tool_call_id=item.call_id, name=item.name)
    return AIMessage.model_validate({key: value for key, value in item.message.items() if key in _KEPT_FIELDS})


def read_items(items: list[SpokenItem | ReplyItem | ResultItem]) -> list[BaseMessage]:
    """Raise ValueError for a reply that is not one of ours."""
    try:
        return [_message(item) for item in items]
    except ValidationError as exc:
        msg = "An earlier step is not valid."
        raise ValueError(msg) from exc


async def decide(
    model: ActionModel,
    user_id: UUID,
    policy: ModelProviderPolicySnapshot,
    tools: list[dict[str, Any]],
    context: dict[str, Any],
    messages: list[BaseMessage],
) -> ActionStep:
    functions = [
        {"type": "function", "function": {key: tool[key] for key in ("name", "description", "parameters")}}
        for tool in tools
    ]
    system = SystemMessage(f"{ACTION_INSTRUCTIONS}\n\n{TRANSCRIPT_INSTRUCTIONS}\n\n{screen_context(context)}")
    try:
        llm = await asyncio.to_thread(
            get_llm,
            [{"provider": model.provider, "name": model.name, "metadata": {}}],
            user_id,
            max_tokens=_MAX_TOKENS,
            provider_policy=policy,
        )
        async with asyncio.timeout(_STEP_TIMEOUT_S):
            reply = await llm.bind_tools(functions).ainvoke([system, *messages])
    except Exception as exc:
        # Every provider raises its own errors, and their text can echo the request.
        await logger.awarning("The action model of %s failed: %s", model.provider, type(exc).__name__)
        raise ActionModelError from exc
    return _step(reply)


def _step(reply: AIMessage) -> ActionStep:
    for call in (*reply.tool_calls, *reply.invalid_tool_calls):
        call["id"] = call.get("id") or f"call_{uuid.uuid4().hex}"
    message = reply.model_dump(mode="json", include=_KEPT_FIELDS)
    calls = [
        ActionCall(call_id=call["id"], name=call["name"], arguments=json.dumps(call["args"], ensure_ascii=False))
        for call in message["tool_calls"]
    ]
    # The browser answers these with an error, so that the model can correct itself.
    broken = [
        ActionCall(call_id=call["id"], name=call["name"] or "unknown", arguments=call["args"] or "?")
        for call in message["invalid_tool_calls"]
    ]
    return ActionStep(text=str(reply.text).strip(), calls=[*calls, *broken], message=message)
