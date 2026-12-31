"""Get an Amazon product with ScrapingRabbit."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.schema.data import Data

from lfx_bundles.scrapingrabbit.scrapingrabbit_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    ScrapingRabbitAPIError,
    error_data,
    request_object,
    require_text,
)


class ScrapingRabbitAmazonProductComponent(Component):
    """Return one Amazon product page as structured data."""

    display_name = "ScrapingRabbit Amazon Product"
    description = "Get the title, price, availability, rating, images and details of an Amazon product."
    documentation = "https://scrapingrabbit.com/apis/amazon-products-api"
    icon = "Rabbit"
    name = "ScrapingRabbitAmazonProduct"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="ScrapingRabbit API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="url",
            display_name="Product URL",
            info="An Amazon product link with /dp/ or /gp/product/ and the ASIN in it, from any supported Amazon site.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for ScrapingRabbit to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Product", name="product", method="get_product"),
    ]

    async def get_product(self) -> Data:
        """Return the product as one ``Data``; the title is the ``text``."""
        try:
            url = require_text(self.url, "Product URL", "https://www.amazon.com/dp/0735211299")
            # This endpoint wraps the product in a second data object.
            product = (await request_object(self, "/amazon/products", {"url": url})).get("data")
            if not isinstance(product, dict):
                msg = "ScrapingRabbit returned an answer without a product."
                raise ScrapingRabbitAPIError(msg)
        except ScrapingRabbitAPIError as exc:
            return await error_data(self, exc)

        result = Data(data={**product, "text": str(product.get("title") or "")})
        self.status = result
        return result
