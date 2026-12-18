import asyncio

from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import (
    BoolInput,
    DropdownInput,
    FloatInput,
    MessageTextInput,
    SecretStrInput,
    StrInput,
)
from lfx.schema.data import Data
from lfx.template.field.base import Output
from lfx_pixelrouter.client import generate


class PixelRouterGenerationComponent(Component):
    display_name = "Pixel Router"
    description = "Generate one image or video from text. Sandbox keys return saved samples."
    documentation = "https://pixelrouter.ai/docs"
    icon = "Image"
    inputs = [
        SecretStrInput(name="api_key", display_name="Pixel Router API Key", required=True, password=True),
        MessageTextInput(name="prompt", display_name="Prompt", required=True),
        DropdownInput(name="media_type", display_name="Output type", options=["image", "video"], value="image"),
        DropdownInput(name="ratio", display_name="Aspect ratio", options=["16:9", "9:16", "1:1"], value="16:9"),
        StrInput(name="model_id", display_name="Model", value="auto", info="auto or provider/model"),
        FloatInput(name="max_usd", display_name="Maximum USD per output", value=0.25, required=True),
        BoolInput(name="allow_live", display_name="Allow live charges", value=False),
    ]
    outputs = [Output(display_name="Media", name="media", method="generate_media")]

    async def generate_media(self) -> Data:
        key = self.api_key
        if hasattr(key, "get_secret_value"):
            key = key.get_secret_value()
        if not self.allow_live and not (key or "").strip().startswith("pr_test_"):
            msg = "Use a sandbox key or enable live charges."
            raise ValueError(msg)
        result = await asyncio.to_thread(
            generate, self.media_type, self.prompt, self.ratio, self.model_id, key=key, limit=self.max_usd
        )
        return Data(data=result)
