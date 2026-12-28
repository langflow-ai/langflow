import httpx
from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, MessageTextInput, Output, SecretStrInput, StrInput
from lfx.schema.data import Data


class LexmountWebFetchComponent(Component):
    display_name = "Lexmount Web Fetch"
    description = "Extract text, links, and source metadata from a public web page using Lexmount."
    documentation = "https://docs.browser.lexmount.com/webfetch"
    icon = "Globe"
    name = "LexmountWebFetch"

    inputs = [
        SecretStrInput(name="api_key", display_name="Lexmount API Key", required=True),
        StrInput(name="project_id", display_name="Project ID", required=True),
        MessageTextInput(
            name="url",
            display_name="URL",
            required=True,
            tool_mode=True,
            info="Public HTTP or HTTPS URL to send to Lexmount. Do not include secrets.",
        ),
        DropdownInput(
            name="engine",
            display_name="Rendering Engine",
            options=[
                "auto",
                "http",
                "chrome",
                "chrome_cdp",
                "lightmount_lite",
                "lightmount_dcl",
                "lightmount_domstable",
            ],
            value="auto",
            advanced=True,
            info="Use Chrome for pages that require JavaScript.",
        ),
    ]
    outputs = [Output(name="page", display_name="Page", method="fetch_page")]

    async def fetch_page(self) -> Data:
        url = self.url.strip()
        try:
            target = httpx.URL(url)
        except httpx.InvalidURL:
            msg = "Invalid page URL."
            raise ValueError(msg) from None
        if target.scheme not in {"http", "https"} or not target.host or target.userinfo:
            msg = "Provide an HTTP or HTTPS page URL without credentials."
            raise ValueError(msg)

        headers = {"X-API-Key": self.api_key.strip(), "X-Project-Id": self.project_id.strip()}
        if not all(headers.values()):
            msg = "A Lexmount API key and project ID are required."
            raise ValueError(msg)

        # Allow time for the service's 30-second extraction deadline.
        try:
            async with httpx.AsyncClient(timeout=40) as client:
                response = await client.post(
                    "https://api.lexmount.com/v1/extract",
                    headers=headers,
                    json={"extract": {"url": url, "options": {"engine_preference": self.engine}}},
                )
        except httpx.TimeoutException:
            msg = "Lexmount Web Fetch timed out."
            raise ValueError(msg) from None
        except (httpx.RequestError, UnicodeError):
            msg = "Could not send the Lexmount Web Fetch request. Check credentials and connectivity."
            raise ValueError(msg) from None

        if not response.is_success:
            msg = f"Lexmount Web Fetch failed (HTTP {response.status_code})."
            raise ValueError(msg)
        try:
            payload = response.json()
        except ValueError:
            msg = "Lexmount returned invalid JSON."
            raise ValueError(msg) from None
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict) or payload.get("error"):
            msg = "Lexmount returned no extraction result."
            raise ValueError(msg)
        status = result.get("status_code")
        if isinstance(status, int) and status >= httpx.codes.BAD_REQUEST:
            msg = f"The target page returned HTTP {status}."
            raise ValueError(msg)
        text = result.get("main_text")
        if not isinstance(text, str) or not text.strip():
            msg = "Lexmount found no page text. Check the URL or try a different rendering engine."
            raise ValueError(msg)

        page = Data(
            data={
                "text": text,
                "url": url,
                "source": result.get("final_url") or url,
                "title": result.get("title"),
                "author": result.get("author"),
                "publish_time": result.get("publish_time"),
                "links": result.get("links") or [],
                "images": result.get("images") or [],
            }
        )
        self.status = page
        return page
