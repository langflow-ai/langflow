"""Hailuo video generation component."""

from lfx_acedatacloud_hailuo.components.base import AceGenerationComponent, generation_inputs


class HailuoGenerateComponent(AceGenerationComponent):
    display_name = "Hailuo Generate by Ace Data Cloud"
    description = "Generate a Hailuo video from text or a first image."
    icon = "Hailuo"
    documentation = "https://github.com/AceDataCloud/LangflowAceDataCloud/blob/main/guides/hailuo.md"
    service_name = "hailuo"
    inputs = generation_inputs("hailuo")
