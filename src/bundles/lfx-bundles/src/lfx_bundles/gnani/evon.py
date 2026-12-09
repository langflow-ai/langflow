from langchain_openai import ChatOpenAI
from lfx.base.models.model import LCModelComponent
from lfx.field_typing import LanguageModel
from lfx.io import SecretStrInput
from lfx.utils.secrets import secret_value_to_str
from pydantic import SecretStr


class GnaniEvonComponent(LCModelComponent):
    display_name = "Gnani Evon"
    description = "Generate text or connect Evon v3.5 to an agent as its language model."
    name = "GnaniEvon"
    icon = "Brain"
    documentation = "https://docs.gnani.ai/api/LLM/overview"

    inputs = [
        *LCModelComponent.get_base_inputs(),
        SecretStrInput(name="api_key", display_name="Gnani API Key", value="GNANI_API_KEY", required=True),
    ]

    def build_model(self) -> LanguageModel:
        key = secret_value_to_str(self.api_key, strip=True)
        if not key:
            msg = "A Gnani API key is required."
            raise ValueError(msg)
        return ChatOpenAI(
            model="evon-v3.5",
            base_url="https://api.vachana.ai/v1",
            api_key=SecretStr(key),
            streaming=bool(self.stream),
            use_responses_api=False,
        )
