"""Midjourney task reader."""

from lfx_acedatacloud.components.base import AceTaskComponent, task_inputs


class MidjourneyRetrieveTaskComponent(AceTaskComponent):
    display_name = "Midjourney Retrieve Task by Ace Data Cloud"
    description = "Retrieve the result of an existing Midjourney task."
    icon = "Image"
    documentation = "https://github.com/AceDataCloud/LangflowAceDataCloud/blob/main/guides/midjourney.md"
    service_name = "midjourney"
    inputs = task_inputs("midjourney")
