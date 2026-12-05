from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, HandleInput, MultilineInput, Output, SecretStrInput
from lfx.schema.data import Data
from lfx.schema.message import Message

GPT_LIVE_PROVIDER = "OpenAI GPT-Live"
GPT_LIVE_MODEL = "gpt-live-1.1"
# GPT-Live answers general questions itself unless told otherwise; in testing it
# guessed store hours instead of asking the flow. The flow is the only source of
# business facts, so every business question must be delegated.
DEFAULT_VOICE_INSTRUCTIONS = (
    "You are the voice of this assistant. Keep answers short and natural for speech. "
    "You know nothing about this business yourself: its data, orders, hours, locations, "
    "prices and policies are only known to your tool. Delegate every question about the "
    "business, even if it seems general, and never guess. Only greetings and small talk may "
    "be answered without delegating. Say a short filler while you wait, then speak the result."
)


def _text(value: Any) -> str:
    """Plain text of whatever a port or tool hands over."""
    if value is None:
        return ""
    if isinstance(value, Message):
        return value.text or ""
    if isinstance(value, Data):
        return value.get_text() or ""
    if isinstance(value, list):
        return "\n".join(filter(None, (_text(v) for v in value)))
    return str(value)


class VoiceAgentComponent(Component):
    """The agent a caller talks to in a live voice call.

    The voice model runs at the provider, not in this graph: the caller's app streams
    audio to it directly, and ``/api/v1/voice/live`` reads this node's settings to open
    the call. When the voice model hands a question over, the flow runs once: Voice
    Input gives this node the caller's words, this node asks its tool (with the call's
    history from Memory), and the reply goes on to Voice Output to be spoken.
    """

    display_name = "Voice Agent"
    description = (
        "Answers a live voice call. The voice model hands each question to the tool you connect, "
        "for example an Agent in Tool Mode, and speaks its reply."
    )
    icon = "AudioLines"
    name = "VoiceAgent"
    beta = True

    inputs = [
        HandleInput(
            name="input_value",
            display_name="Caller",
            info="The caller's words, from Voice Input.",
            input_types=["Message"],
            required=True,
        ),
        HandleInput(
            name="tools",
            display_name="Tools",
            info="Answers the caller's questions. Connect one tool, usually an Agent in Tool Mode with your own tools.",
            input_types=["Tool"],
            is_list=True,
            required=True,
        ),
        HandleInput(
            name="memory",
            display_name="Memory",
            info="Earlier turns of the call, usually from Message History, sent to the tool with each question.",
            input_types=["Message"],
            required=False,
        ),
        DropdownInput(
            name="provider",
            display_name="Voice Provider",
            options=[GPT_LIVE_PROVIDER],
            value=GPT_LIVE_PROVIDER,
        ),
        DropdownInput(
            name="model_name",
            display_name="Voice Model",
            options=[GPT_LIVE_MODEL],
            value=GPT_LIVE_MODEL,
            combobox=True,
        ),
        SecretStrInput(
            name="api_key",
            display_name="API Key",
            info="Overrides global provider settings. Leave blank to use your pre-configured API Key.",
            required=False,
        ),
        MultilineInput(
            name="instructions",
            display_name="Voice Instructions",
            info="How the voice model talks, and when it hands a question to the tool.",
            value=DEFAULT_VOICE_INSTRUCTIONS,
        ),
    ]
    outputs = [
        Output(display_name="Reply", name="message", method="reply"),
    ]

    async def reply(self) -> Message:
        tools = [tool for tool in (self.tools or []) if tool is not None]
        if len(tools) != 1:
            # GPT-Live hands over a question without naming a tool, so there is nothing to choose with.
            msg = (
                f"{self.provider} hands over one question at a time, so the Voice Agent takes exactly one tool "
                f"(got {len(tools)}: {', '.join(t.name for t in tools) or 'none'}). Connect an Agent in Tool Mode "
                "that holds your tools, and turn off its other actions in its tool actions list."
            )
            raise ValueError(msg)
        tool = tools[0]
        question = _text(self.input_value).strip()
        history = _text(self.memory).strip()
        ask = f"Conversation so far:\n{history}\n\nCaller: {question}" if history else question

        result = await tool.ainvoke(self._tool_args(tool, ask))
        text = _text(result)
        self.status = text
        return Message(text=text)

    @staticmethod
    def _tool_args(tool: Any, ask: str) -> dict[str, str]:
        """Put the question in the tool's text field: ``input_value`` on a component in Tool Mode."""
        fields = list(getattr(tool, "args", {}) or {})
        if "input_value" in fields:
            return {"input_value": ask}
        if len(fields) == 1:
            return {fields[0]: ask}
        msg = f"The tool '{tool.name}' needs fields {fields}; the Voice Agent can only send it the caller's question."
        raise ValueError(msg)
