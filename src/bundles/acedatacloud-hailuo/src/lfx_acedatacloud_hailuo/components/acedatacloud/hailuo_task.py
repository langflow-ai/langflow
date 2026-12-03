"""Hailuo task reader."""

from lfx_acedatacloud_hailuo.components.base import AceTaskComponent, task_inputs


class HailuoRetrieveTaskComponent(AceTaskComponent):
    display_name = "Hailuo Retrieve Task by Ace Data Cloud"
    description = "Retrieve the result of an existing Hailuo task."
    icon = "Hailuo"
    documentation = "https://github.com/AceDataCloud/LangflowAceDataCloud/blob/main/guides/hailuo.md"
    service_name = "hailuo"
    inputs = task_inputs("hailuo")
