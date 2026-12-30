import httpx
from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.inputs.inputs import DropdownInput, SecretStrInput
from lfx.utils.ssrf_httpx import ssrf_protected_openai_clients_for_url, ssrf_safe_httpx_get
from pydantic import SecretStr

XINDU_BASE_URL = "https://xindu.xyz/v1"
DEFAULT_MODEL = "gpt-6.3-astra"


class XinduComponent(LCModelComponent):
    """Generate text with a model available to the supplied Xindu key."""

    display_name = "Xindu"
    description = "Generate text or provide a Xindu language model to another component."
    documentation = "https://docs.langflow.org/bundles-xindu"
    icon = "Xindu"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        DropdownInput(
            name="model_name",
            display_name="Model",
            options=[DEFAULT_MODEL, "claude-opus-5-6", "gemini-4-argon"],
            value=DEFAULT_MODEL,
            refresh_button=True,
            required=True,
        ),
        SecretStrInput(
            name="xindu_api_key",
            display_name="Xindu API Key",
            required=True,
            info="Get an API key at https://xindu.xyz",
        ),
    ]

    def _api_key(self) -> str:
        key = self.xindu_api_key
        return (key.get_secret_value() if isinstance(key, SecretStr) else key or "").strip()

    def fetch_models(self) -> list[str]:
        """Read model IDs without using the server's OpenAI credentials."""
        key = self._api_key()
        if not key:
            return []
        try:
            response = ssrf_safe_httpx_get(
                f"{XINDU_BASE_URL}/models",
                headers={"Authorization": f"Bearer {key}"},
                timeout=10,
                follow_redirects=False,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return []
        if not isinstance(payload, dict) or payload.get("error") is not None:
            return []
        rows = payload.get("data")
        if not isinstance(rows, list):
            return []
        return sorted(
            {
                row["id"].strip()
                for row in rows
                if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
            }
        )

    def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:  # noqa: ARG002
        """Keep the selected model and previous choices when discovery fails."""
        field = build_config["model_name"]
        if not self._api_key():
            field["info"] = "Enter a Xindu API key to refresh the model list."
            return build_config
        models = self.fetch_models()
        if not models:
            field["info"] = "No models were loaded. Check the Xindu API key and refresh."
            return build_config
        selected = field.get("value")
        if selected and selected not in models:
            models.insert(0, selected)
        field["options"] = models
        field["info"] = ""
        return build_config

    def build_model(self) -> LanguageModel:
        key = self._api_key()
        if not key:
            msg = "A Xindu API key is required."
            raise ValueError(msg)
        model = (self.model_name or "").strip()
        if not model:
            msg = "Select a Xindu model."
            raise ValueError(msg)
        clients = ssrf_protected_openai_clients_for_url(XINDU_BASE_URL)
        return ChatOpenAI(
            model=model,
            base_url=XINDU_BASE_URL,
            api_key=SecretStr(key),
            use_responses_api=model == DEFAULT_MODEL,
            http_client=clients.get("http_client"),
            http_async_client=clients.get("http_async_client"),
        )
