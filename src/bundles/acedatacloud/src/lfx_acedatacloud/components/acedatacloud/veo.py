"""Veo generation component."""

from lfx_acedatacloud.components.base import AceGenerationComponent, generation_inputs


class VeoGenerateComponent(AceGenerationComponent):
    display_name = "Veo Generate by Ace Data Cloud"
    description = "Generate a Veo video from text, frames, or reference images."
    icon = "Clapperboard"
    documentation = "https://github.com/AceDataCloud/LangflowAceDataCloud/blob/main/guides/veo.md"
    service_name = "veo"
    inputs = generation_inputs("veo")
