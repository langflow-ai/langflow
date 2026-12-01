"""Midjourney generation component."""

from lfx_acedatacloud.components.base import AceGenerationComponent, generation_inputs


class MidjourneyGenerateComponent(AceGenerationComponent):
    display_name = "Midjourney Generate by Ace Data Cloud"
    description = "Generate a Midjourney image from text."
    icon = "Image"
    documentation = "https://github.com/AceDataCloud/LangflowAceDataCloud/blob/main/guides/midjourney.md"
    service_name = "midjourney"
    inputs = generation_inputs("midjourney")
