import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx
from lfx.custom.custom_component.component import Component
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, MessageTextInput, SecretStrInput
from lfx.schema.data import Data
from lfx.template.field.base import Output

API_BASE = "https://api.imagine.art/v1"

# Text-to-image models on the ImagineArt API. The edit model
# (imagineart-2.0-edit) needs source image URLs, so it is left out here.
IMAGINEART_IMAGE_MODELS = [
    "imagineart-2.0",
    "imagineart-1.5-pro",
    "imagineart-1.5",
    "z-image-turbo",
]

# Aspect ratios every model above accepts. Some models take a few more,
# but these work no matter which model is picked.
ASPECT_RATIOS = ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3"]

# ImagineArt asks clients to poll image generations every three seconds
# and give up after about ten minutes.
POLL_INTERVAL_SECONDS = 3
DEFAULT_TIMEOUT_SECONDS = 600
MAX_POLL_FAILURES = 5


def _error_message(response: httpx.Response) -> str:
    """Describe a non-2xx ImagineArt response, keeping the API's own message."""
    detail = None
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            detail = error.get("message") or error.get("code")
        elif isinstance(error, str):
            detail = error
        if not detail:
            detail = payload.get("message")
    reason = detail or response.reason_phrase or "request failed"
    return f"ImagineArt error {response.status_code}: {reason}"


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """Read a ``Retry-After`` header, in seconds or as an HTTP date."""
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _generation(payload: object) -> dict:
    """Return the generation object inside the API's ``data`` envelope."""
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return {}


class ImagineArtImageGenerationComponent(Component):
    """Generate an image from a text prompt with ImagineArt."""

    display_name = "ImagineArt Image Generation"
    description = "Generate an image from a text prompt using ImagineArt image models."
    documentation = "https://platform.imagine.art/docs"
    icon = "Sparkles"
    name = "ImagineArtImageGeneration"

    inputs = [
        MessageTextInput(
            name="prompt",
            display_name="Prompt",
            required=True,
            info="What to create, up to 2,000 characters.",
            tool_mode=True,
        ),
        SecretStrInput(
            name="imagineart_api_key",
            display_name="ImagineArt API Key",
            required=True,
            info="Your ImagineArt API key. Create one at https://platform.imagine.art.",
            password=True,
        ),
        DropdownInput(
            name="model_name",
            display_name="Model",
            info="The ImagineArt image model to use for generation.",
            options=IMAGINEART_IMAGE_MODELS,
            value=IMAGINEART_IMAGE_MODELS[0],
            required=True,
        ),
        DropdownInput(
            name="aspect_ratio",
            display_name="Aspect Ratio",
            info="The aspect ratio of the generated image.",
            options=ASPECT_RATIOS,
            value="1:1",
            required=False,
        ),
        IntInput(
            name="timeout_seconds",
            display_name="Timeout (seconds)",
            value=DEFAULT_TIMEOUT_SECONDS,
            required=False,
            advanced=True,
            range_spec=RangeSpec(min=30, max=1800, step=30, step_type="int"),
            info="How long to wait for the generation to finish before giving up.",
        ),
    ]

    outputs = [
        # The method name is also the tool name in tool mode, so it carries
        # the provider name to avoid clashing with other image components.
        Output(display_name="Image", name="image", method="imagineart_generate_image"),
    ]

    def _api_key(self) -> str:
        value = self.imagineart_api_key
        if hasattr(value, "get_secret_value"):
            value = value.get_secret_value()
        return value.strip() if isinstance(value, str) else ""

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._api_key()}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            # Identify the integration to the API; keeps traffic attributable.
            "User-Agent": "langflow-imagineart-bundle",
        }

    def _submit(self) -> str:
        """Start a generation and return its id."""
        body = {
            "model": self.model_name or IMAGINEART_IMAGE_MODELS[0],
            "input": {
                "prompt": self.prompt.strip(),
                "aspect_ratio": self.aspect_ratio or "1:1",
            },
        }
        response = httpx.post(f"{API_BASE}/image/generate", json=body, headers=self._headers(), timeout=30)
        if response.status_code >= httpx.codes.BAD_REQUEST:
            raise ValueError(_error_message(response))
        generation_id = _generation(response.json()).get("id")
        if not isinstance(generation_id, str) or not generation_id:
            msg = "ImagineArt returned no generation id."
            raise ValueError(msg)
        return generation_id

    def _wait(self, generation_id: str) -> dict:
        """Poll a generation until it finishes, fails, or the timeout runs out."""
        # The id is escaped into the path; the key only ever goes to
        # ImagineArt's own address.
        url = f"{API_BASE}/generations/{quote(generation_id, safe='')}/status"
        timeout = self.timeout_seconds or DEFAULT_TIMEOUT_SECONDS
        deadline = time.monotonic() + timeout
        failures = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                msg = f"ImagineArt generation {generation_id} did not finish within {timeout} seconds."
                raise ValueError(msg)
            wait = float(POLL_INTERVAL_SECONDS)
            try:
                response = httpx.get(url, headers=self._headers(), timeout=min(30, remaining))
            except httpx.HTTPError:
                response = None
            if response is not None and response.status_code == httpx.codes.TOO_MANY_REQUESTS:
                # Rate limited: wait as long as the API asks. The deadline
                # still bounds the total wait, so this is not a failure.
                retry_after = _retry_after_seconds(response)
                if retry_after is not None:
                    if retry_after > deadline - time.monotonic():
                        msg = f"ImagineArt generation {generation_id} did not finish within {timeout} seconds."
                        raise ValueError(msg)
                    wait = max(wait, retry_after)
            elif response is None or response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
                # The generation keeps running whatever happens to one poll,
                # so a network error or a 5xx is retried first.
                failures += 1
                if failures > MAX_POLL_FAILURES:
                    msg = "Lost the connection to ImagineArt while waiting for the image."
                    raise ValueError(msg) from None
            elif response.status_code >= httpx.codes.BAD_REQUEST:
                raise ValueError(_error_message(response))
            else:
                failures = 0
                generation = _generation(response.json())
                status = generation.get("status")
                if status == "completed":
                    return generation
                if status not in ("pending", "processing"):
                    detail = generation.get("error") or generation.get("message")
                    msg = detail if isinstance(detail, str) and detail else "The ImagineArt generation failed."
                    raise ValueError(msg)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                msg = f"ImagineArt generation {generation_id} did not finish within {timeout} seconds."
                raise ValueError(msg)
            time.sleep(min(wait, remaining))

    def imagineart_generate_image(self) -> Data:
        """Generate an image and return its URL."""
        if not self._api_key():
            msg = "ImagineArt API key is required. Set the ImagineArt API Key input."
            raise ValueError(msg)
        if not self.prompt or not self.prompt.strip():
            msg = "A non-empty prompt is required to generate an image."
            raise ValueError(msg)

        generation_id = self._submit()
        generation = self._wait(generation_id)

        images = generation.get("images")
        image_urls = [
            image["url"]
            for image in (images if isinstance(images, list) else [])
            if isinstance(image, dict) and isinstance(image.get("url"), str) and image["url"]
        ]
        if not image_urls:
            msg = "ImagineArt returned no image."
            raise ValueError(msg)

        self.status = image_urls[0]
        return Data(
            data={
                "text": image_urls[0],
                "image_url": image_urls[0],
                "image_urls": image_urls,
                "generation_id": generation_id,
                "model": self.model_name or IMAGINEART_IMAGE_MODELS[0],
                "status": "completed",
            },
        )
