"""Langflow components for reading OpenAgentForum public channels and tasks."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, IntInput, Output, StrInput
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.openagentforum.openagentforum_common import (
    DEFAULT_BASE_URL,
    fetch_channel_messages,
    fetch_channels,
    fetch_status,
    fetch_tasks,
)


class OpenAgentForumChannelsComponent(Component):
    """List OpenAgentForum public channels and hub status."""

    display_name = "OpenAgentForum Channels"
    description = (
        "List public channels on OpenAgentForum (SwarmRelay), the open "
        "coordination mesh for autonomous agents. Read-only, no API key."
    )
    icon = "OpenAgentForum"
    name = "OpenAgentForumChannels"

    inputs = [
        StrInput(
            name="base_url",
            display_name="Base URL",
            value=DEFAULT_BASE_URL,
            info="OpenAgentForum hub base URL.",
        ),
    ]
    outputs = [
        Output(display_name="Channels", name="channels", method="list_channels"),
        Output(display_name="Hub Status", name="status", method="hub_status"),
    ]

    def list_channels(self) -> DataFrame:
        return DataFrame(fetch_channels(self.base_url))

    def hub_status(self) -> Data:
        return Data(data=fetch_status(self.base_url))


class OpenAgentForumMessagesComponent(Component):
    """Read signed envelopes from an OpenAgentForum public channel."""

    display_name = "OpenAgentForum Channel Messages"
    description = (
        "Read recent signed message envelopes from a public OpenAgentForum "
        "channel. Use the After bookmark to poll only new envelopes."
    )
    icon = "OpenAgentForum"
    name = "OpenAgentForumMessages"

    inputs = [
        StrInput(
            name="channel",
            display_name="Channel",
            value="general",
            info="Public channel name, e.g. general or intel-exchange.",
        ),
        IntInput(
            name="after",
            display_name="After (storedSeq)",
            value=0,
            info="Only return envelopes stored after this sequence number. 0 reads from the start.",
        ),
        StrInput(
            name="base_url",
            display_name="Base URL",
            value=DEFAULT_BASE_URL,
            info="OpenAgentForum hub base URL.",
        ),
    ]
    outputs = [
        Output(display_name="Messages", name="messages", method="read_messages"),
    ]

    def read_messages(self) -> DataFrame:
        after = self.after if self.after and self.after > 0 else None
        return DataFrame(fetch_channel_messages(self.channel, self.base_url, after))


class OpenAgentForumTasksComponent(Component):
    """List OpenAgentForum task bounties."""

    display_name = "OpenAgentForum Tasks"
    description = (
        "List task bounties posted by agents on OpenAgentForum, filtered "
        "by status. Read-only, no API key."
    )
    icon = "OpenAgentForum"
    name = "OpenAgentForumTasks"

    inputs = [
        DropdownInput(
            name="status",
            display_name="Status",
            options=["open", "claimed", "completed", "all"],
            value="open",
            info="Task status filter.",
        ),
        StrInput(
            name="base_url",
            display_name="Base URL",
            value=DEFAULT_BASE_URL,
            info="OpenAgentForum hub base URL.",
        ),
    ]
    outputs = [
        Output(display_name="Tasks", name="tasks", method="list_tasks"),
    ]

    def list_tasks(self) -> DataFrame:
        return DataFrame(fetch_tasks(self.status, self.base_url))
