"""Generate post ideas with SupaBird."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, IntInput, MessageTextInput, MultilineInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.supabird.supabird_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SupaBirdAPIError,
    supabird_request,
)

WRITING_STYLES = ["myStyle", "creators"]
IDEA_SOURCES = ["user", "creator"]
MIN_IDEAS = 5
MAX_IDEAS = 20
MAX_CREATORS = 10


class SupaBirdGenerateIdeasComponent(Component):
    """Write post ideas in your voice or in the style of creators you follow.

    SupaBird writes ideas as a background job that usually takes 30 seconds to 3
    minutes; the component waits for it. The ideas are also saved to Saved posts in
    SupaBird.
    """

    display_name = "SupaBird Generate Ideas"
    description = "Generate post ideas in your own voice or in the style of creators, with SupaBird."
    documentation = DOCUMENTATION_URL
    icon = "SupaBird"
    name = "SupaBirdGenerateIdeas"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="SupaBird API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="writing_style",
            display_name="Writing Style",
            info="myStyle writes in your own voice; creators writes in the style of the creators you follow.",
            options=WRITING_STYLES,
            value="myStyle",
            tool_mode=True,
        ),
        DropdownInput(
            name="idea_source",
            display_name="Idea Source",
            info="Where the ideas come from: your own posts (user) or creators' posts (creator).",
            options=IDEA_SOURCES,
            value="user",
            tool_mode=True,
        ),
        MessageTextInput(
            name="creators",
            display_name="Creators",
            info="Comma-separated X handles, up to 10. Needed for the creator source or the creators style "
            "unless SupaBird already has your creators.",
            tool_mode=True,
        ),
        IntInput(
            name="number_of_posts",
            display_name="Number of Ideas",
            info="How many ideas to write, from 5 to 20.",
            value=10,
            tool_mode=True,
        ),
        MultilineInput(
            name="instructions",
            display_name="Instructions",
            info="Guidance in your own words: topics, tone, length. Up to 2,000 characters.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="social_set",
            display_name="Social Set",
            info="The name, id or handle of the social set whose X account's voice to use. "
            "Leave empty for the default set.",
            advanced=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for each SupaBird request. The job itself is awaited for up to four minutes.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Ideas", name="ideas", method="generate_ideas"),
    ]

    def _build_body(self) -> dict[str, Any]:
        writing_style = str(self.writing_style or "")
        if writing_style not in WRITING_STYLES:
            msg = f"Choose Writing Style from: {', '.join(WRITING_STYLES)}; got {writing_style!r}."
            raise SupaBirdAPIError(msg)
        idea_source = str(self.idea_source or "")
        if idea_source not in IDEA_SOURCES:
            msg = f"Choose Idea Source from: {', '.join(IDEA_SOURCES)}; got {idea_source!r}."
            raise SupaBirdAPIError(msg)
        count = 10 if self.number_of_posts is None else int(self.number_of_posts)
        if not MIN_IDEAS <= count <= MAX_IDEAS:
            msg = f"Number of Ideas must be from 5 to 20; got {count}."
            raise SupaBirdAPIError(msg)
        body: dict[str, Any] = {"writing_style": writing_style, "idea_source": idea_source, "number_of_posts": count}
        creators = [item.strip().removeprefix("@") for item in str(self.creators or "").split(",") if item.strip()]
        if len(creators) > MAX_CREATORS:
            msg = "Creators takes at most 10 handles."
            raise SupaBirdAPIError(msg)
        if creators:
            body["creators"] = creators
        instructions = str(self.instructions or "").strip()
        if instructions:
            body["instructions"] = instructions[:2000]
        social_set = str(self.social_set or "").strip()
        if social_set:
            body["social_set"] = social_set
        return body

    async def generate_ideas(self) -> DataFrame:
        """Start the job, wait for it and return one row per idea, with the idea as ``text``."""
        try:
            job = await supabird_request(
                "POST",
                "/v1/ideas",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                json_body=self._build_body(),
            )
        except SupaBirdAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(text=str(exc), data={"error": str(exc)})])
        posts = job.get("posts")
        ideas = [
            Data(text=str(item.get("content") or ""), data=item)
            for item in (posts if isinstance(posts, list) else [])
            if isinstance(item, dict)
        ]
        self.status = ideas
        return DataFrame(ideas)
