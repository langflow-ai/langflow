from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.schema import Data

from lfx_pixeldojo.client import PixelDojo

MAX_SECONDS = 20


class PixelDojoMedia(Component):
    display_name = "PixelDojo Media"
    name = "PixelDojoMedia"
    icon = "Image"
    description = "Create images and videos with PixelDojo credits or check an existing job."
    inputs = [
        SecretStrInput(name="api_key", display_name="PixelDojo API Key", required=True),
        DropdownInput(
            name="operation",
            display_name="Action",
            options=[
                "Generate Image",
                "Edit Image",
                "Generate Video",
                "Animate Image",
                "Check Job",
            ],
            value="Generate Image",
        ),
        MessageTextInput(name="prompt", display_name="Prompt"),
        MessageTextInput(name="image_url", display_name="Image URL (HTTPS)"),
        IntInput(name="seconds", display_name="Video Duration (seconds)", value=5),
        MessageTextInput(name="job_id", display_name="Job ID (Check Job only)"),
    ]
    outputs = [Output(name="result", display_name="Job and Media", method="build_result")]

    def select_integration_capabilities(self, capability_ids: tuple[str, ...]) -> tuple[str, ...]:
        action = "status" if self.operation == "Check Job" else "generate"
        return tuple(key for key in capability_ids if key == f"pixeldojo.media.{action}")

    def build_result(self) -> Data:
        key = self.api_key.get_secret_value() if hasattr(self.api_key, "get_secret_value") else self.api_key
        client = PixelDojo(key or "")
        if self.operation == "Check Job":
            if not self.job_id or not self.job_id.startswith("job_"):
                msg = "Enter a PixelDojo job ID"
                raise ValueError(msg)
            job = client.status(self.job_id)
        else:
            if not self.prompt or not self.prompt.strip() or self.job_id:
                msg = "Supply a prompt. Select Check Job to read a job ID."
                raise ValueError(msg)
            model = {
                "Generate Image": "p-image",
                "Edit Image": "p-image-edit",
                "Generate Video": "p-video",
                "Animate Image": "p-video",
            }[self.operation]
            params = {"prompt": self.prompt, "aspect_ratio": "16:9"}
            if model == "p-video":
                if type(self.seconds) is not int or not 1 <= self.seconds <= MAX_SECONDS:
                    msg = "Choose 1-20 seconds"
                    raise ValueError(msg)
                params.update(duration=self.seconds, resolution="720p")
            if self.operation in ("Edit Image", "Animate Image"):
                if not (self.image_url or "").startswith("https://"):
                    msg = "Enter an HTTPS image URL"
                    raise ValueError(msg)
                if model == "p-video":
                    params["image"] = self.image_url
                else:
                    params["images"] = [self.image_url]
            elif self.image_url:
                msg = "Select Edit Image or Animate Image for a source image."
                raise ValueError(msg)
            job = client.submit(model, **params)
        output = job.get("output") or {}
        return Data(
            data={
                "job_id": job["jobId"],
                "status": job["status"],
                "url": output.get("video") or next(iter(output.get("images") or []), None),
            }
        )
