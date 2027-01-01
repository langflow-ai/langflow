"""Local structural screening for one piece of incoming text."""

from importlib import import_module

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.data import Data
from lfx.schema.message import Message


class LittleCanaryScreenComponent(Component):
    display_name = "Little Canary Screen"
    description = "Check text locally for structural signs of prompt injection. No model or API key required."
    documentation = (
        "https://github.com/hermes-labs-ai/little-canary/blob/v0.5.2/README.md#screen-in-code-without-a-model"
    )
    icon = "ShieldCheck"
    name = "LittleCanaryScreen"

    inputs = [
        MessageTextInput(
            name="input_text",
            display_name="Text",
            info="One message of up to 4,000 characters. The check uses the original text without trimming it.",
            required=True,
        ),
    ]
    outputs = [Output(name="result", display_name="Screening Result", method="screen")]

    def screen(self) -> Data:
        """Return a routing signal without forwarding the submitted text."""
        try:
            little_canary = import_module("little_canary")
        except ModuleNotFoundError as exc:
            if exc.name != "little_canary":
                raise
            msg = 'Install the Little Canary dependency with uv pip install "lfx-bundles[little-canary]>=1.4.8".'
            raise ImportError(msg) from exc

        text = self.input_text.text if isinstance(self.input_text, Message) else self.input_text
        if not isinstance(text, str) or not text.strip():
            msg = "Enter a non-empty message to screen."
            raise ValueError(msg)

        structural_filter = little_canary.StructuralFilter()
        if len(text) > structural_filter.max_input_length:
            msg = f"Screen at most {structural_filter.max_input_length} characters per message."
            raise ValueError(msg)

        check = structural_filter.check(text)
        route = "review" if check.blocked else "no_match"
        self.status = route
        return Data(text_key="route", data={"route": route, "coverage": "structural_only", "reasons": check.reasons})
