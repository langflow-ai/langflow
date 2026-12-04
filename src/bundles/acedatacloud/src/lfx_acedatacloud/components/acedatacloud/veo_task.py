"""Veo task reader."""

from lfx_acedatacloud.components.base import AceTaskComponent, task_inputs


class VeoRetrieveTaskComponent(AceTaskComponent):
    display_name = "Veo Retrieve Task by Ace Data Cloud"
    description = "Read a submitted task without starting another paid generation."
    icon = "Clapperboard"
    documentation = "https://github.com/AceDataCloud/LangflowAceDataCloud/blob/main/guides/veo.md"
    service_name = "veo"
    inputs = task_inputs("veo")
