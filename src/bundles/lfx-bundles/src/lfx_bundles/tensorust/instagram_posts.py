"""Public Instagram observations for Langflow."""

from __future__ import annotations

import re

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DataInput, MessageTextInput, Output
from lfx.schema.data import Data

from lfx_bundles.tensorust.public_research import browser_url, lookup, public_term, schedule_metadata


class TensorustInstagramPostsComponent(Component):
    display_name = "Instagram Public Posts"
    description = "Send a public username to Tensorust. Return post links, dates, visible counts and source status."
    documentation = "https://docs.langflow.org/bundles-tensorust"
    icon = "Camera"
    name = "TensorustInstagramPosts"

    inputs = [
        DataInput(
            name="schedule_event",
            display_name="Schedule Event",
            info="Connect the Schedule trigger's Event output to record the run ID and scheduled time locally.",
            required=False,
        ),
        MessageTextInput(name="username", display_name="Public Username", required=True, tool_mode=True),
        BoolInput(
            name="include_link",
            display_name="Include Browser Link",
            value=False,
            advanced=True,
            info="Add a link containing the username. Opens only when clicked. Browser comparisons require a pass.",
        ),
    ]
    outputs = [Output(name="snapshot", display_name="Snapshot", method="get_snapshot")]

    async def get_snapshot(self) -> Data:
        """Keep null engagement counts distinct from measured zeroes."""
        target = public_term(self.username, "username").removeprefix("@")
        if not re.fullmatch(r"(?!\.)(?!.*\.\.)[a-zA-Z0-9_.]{1,30}(?<!\.)", target):
            msg = "Enter one public Instagram username without a URL."
            raise ValueError(msg)
        result = await lookup("instagram-posts", {"targets": [target], "premium": False})
        groups = result.get("groups")
        if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], dict):
            msg = "Tensorust returned an invalid Instagram response."
            raise ValueError(msg)
        group = groups[0]
        posts = group.get("posts")
        if (
            not isinstance(posts, list)
            or not all(isinstance(post, dict) and post.get("url") for post in posts)
            or not group.get("status")
            or not isinstance(result.get("observed"), int)
        ):
            msg = "Tensorust returned an incomplete Instagram snapshot."
            raise ValueError(msg)
        visible = sum(row.get("likes") is not None and row.get("comments") is not None for row in posts)
        self.status = f"{group['status']}: {len(posts)} posts, {visible} with visible counts"
        snapshot = {
            **schedule_metadata(self.schedule_event),
            "observed_ms": result["observed"],
            "status": group["status"],
            "posts": posts,
            "returned_count": len(posts),
            "posts_with_visible_counts": visible,
        }
        if self.include_link:
            snapshot["browser_url"] = browser_url("instagram-posts", target=target)
        return Data(data={**snapshot, "text": self.status})
