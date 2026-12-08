"""LangChain Messages model using Ace Data Cloud Bearer authentication."""

from functools import cached_property
from typing import Any

import anthropic
from langchain_anthropic import ChatAnthropic


class AceMessages(ChatAnthropic):
    """Reuse LangChain's native Messages implementation with the Ace credential."""

    @cached_property
    def _client_params(self) -> dict[str, Any]:
        params = dict(super()._client_params)
        params["api_key"] = ""  # Prevent the SDK reading an ambient Anthropic API key.
        params["auth_token"] = self.anthropic_api_key.get_secret_value()
        params["default_headers"] = {
            **{
                key: value
                for key, value in params["default_headers"].items()
                if key.lower() not in {"authorization", "x-api-key"}
            },
            "X-Api-Key": anthropic.Omit(),
        }
        return params
