"""Schedule a post, or save it as a draft, on SupaBird."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, MultilineInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.supabird.supabird_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SupaBirdAPIError,
    supabird_request,
)

MODE_SCHEDULE = "Schedule at a time"
MODE_NEXT_SLOT = "Next free slot"
MODE_DRAFT = "Save as draft"
MODES = [MODE_SCHEDULE, MODE_NEXT_SLOT, MODE_DRAFT]
# TikTok is left out on purpose: it needs a privacy choice the user must make per post.
NETWORKS = ["x", "linkedin", "threads", "bluesky", "instagram", "all"]


def parse_networks(value: Any) -> list[str]:
    """Split a comma-separated list of networks and check each against the supported ones."""
    networks = [item.strip().lower() for item in str(value or "").replace(";", ",").split(",") if item.strip()]
    unknown = [item for item in networks if item not in NETWORKS]
    if unknown:
        msg = f"Unknown network {', '.join(unknown)}. Use any of: {', '.join(NETWORKS)}."
        raise SupaBirdAPIError(msg)
    return list(dict.fromkeys(networks))


def parse_future_time(value: Any) -> str:
    """Check an ISO 8601 time is in the future and return it as given."""
    text = str(value or "").strip()
    if not text:
        msg = "Enter a time in Scheduled At, such as 2027-01-15T09:30:00Z."
        raise SupaBirdAPIError(msg)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        msg = f"Scheduled At must be an ISO 8601 time such as 2027-01-15T09:30:00Z; got {text!r}."
        raise SupaBirdAPIError(msg) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if parsed <= datetime.now(timezone.utc):
        msg = "Scheduled At must be in the future."
        raise SupaBirdAPIError(msg)
    return text


class SupaBirdSchedulePostComponent(Component):
    """Schedule a post on your SupaBird social set, or save it to Drafts.

    The component never posts right away: it schedules at the time you give, in the
    next free posting slot, or saves a draft that you can schedule later in SupaBird.
    """

    display_name = "SupaBird Schedule Post"
    description = "Schedule a post at a time or in your next free slot, or save it as a draft, with SupaBird."
    documentation = DOCUMENTATION_URL
    icon = "SupaBird"
    name = "SupaBirdSchedulePost"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="SupaBird API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MultilineInput(
            name="text",
            display_name="Text",
            info="The post text, up to 25,000 characters.",
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="mode",
            display_name="When",
            info="Schedule at the time in Scheduled At, use the next free posting slot, or save a draft.",
            options=MODES,
            value=MODE_SCHEDULE,
            tool_mode=True,
        ),
        MessageTextInput(
            name="scheduled_at",
            display_name="Scheduled At",
            info="ISO 8601 time in the future, at most a year ahead, such as 2027-01-15T09:30:00Z. "
            "Used only when When is Schedule at a time.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="social_set",
            display_name="Social Set",
            info="The name, id or handle of the social set to post as. "
            "Needed when the account has several sets; leave empty for the default set.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="networks",
            display_name="Networks",
            info="Comma-separated: x, linkedin, threads, bluesky, instagram, or all. Leave empty for X only.",
            advanced=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for each SupaBird request.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Post", name="post", method="schedule_post"),
    ]

    def _build_request(self) -> tuple[str, dict[str, Any]]:
        text = str(self.text or "").strip()
        if not text:
            msg = "Enter the post text."
            raise SupaBirdAPIError(msg)
        mode = str(self.mode or MODE_SCHEDULE)
        if mode not in MODES:
            msg = f"Choose When from: {', '.join(MODES)}; got {mode!r}."
            raise SupaBirdAPIError(msg)
        body: dict[str, Any] = {"text": text}
        networks = parse_networks(self.networks)
        if networks:
            body["networks"] = networks
        social_set = str(self.social_set or "").strip()
        if social_set:
            body["social_set"] = social_set
        if mode == MODE_DRAFT:
            return "/v1/drafts", body
        if mode == MODE_NEXT_SLOT:
            body["next_slot"] = True
        else:
            body["scheduled_at"] = parse_future_time(self.scheduled_at)
        return "/v1/posts", body

    async def schedule_post(self) -> Data:
        """Schedule the post or save the draft, and return what SupaBird answered."""
        try:
            path, body = self._build_request()
            answer = await supabird_request(
                "POST",
                path,
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                json_body=body,
            )
        except SupaBirdAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})
        # A call that ran as a job comes back as the job; the post is its `result`.
        if answer.get("status") == "completed" and isinstance(answer.get("result"), dict):
            answer = answer["result"]
        result = Data(text=text_of(answer), data=answer)
        self.status = result
        return result


def text_of(answer: dict[str, Any]) -> str:
    """One-line summary of a scheduled post or a saved draft."""
    post_id = answer.get("id", "")
    if answer.get("status") == "scheduled":
        return f"Scheduled post {post_id} for {answer.get('scheduled_at', '')}"
    return f"Saved draft {post_id}"
