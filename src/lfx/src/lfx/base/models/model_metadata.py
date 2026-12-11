from typing import Any, TypedDict


class ModelMetadata(TypedDict, total=False):
    """Simple model metadata structure."""

    provider: str  # Provider name (e.g., "anthropic", "groq", "openai")
    name: str  # Model name/ID
    icon: str  # Icon name for UI
    tool_calling: bool  # Whether model supports tool calling (defaults to False)
    reasoning: bool  # Reasoning models (defaults to False)
    search: bool  # Search models (defaults to False)
    preview: bool  # Whether model is in preview/beta (defaults to False)
    not_supported: bool  # Whether model is not supported or deprecated (defaults to False)
    deprecated: bool  # Whether model is deprecated (defaults to False)
    default: bool  # Whether model is a default/recommended option (defaults to False)
    model_type: str  # "llm", "embeddings", or "decision"
    capabilities: list[str]  # Supported decision primitives: choice, boolean, score
    # Optional release date as a Unix epoch (seconds). Populated by live
    # fetches (OpenRouter ``created`` field) and by the models.dev override
    # (``release_date`` parsed as YYYY-MM-DD). Drives newest-first sorting in
    # the unified catalog. 0/absent → unknown; stable sort then preserves the
    # original list order for that tier.
    created: int


def create_model_metadata(
    provider: str,
    name: str,
    icon: str,
    *,
    tool_calling: bool = False,
    reasoning: bool = False,
    search: bool = False,
    preview: bool = False,
    not_supported: bool = False,
    deprecated: bool = False,
    default: bool = False,
    model_type: str = "llm",
    created: int = 0,
) -> ModelMetadata:
    """Helper function to create ModelMetadata with explicit defaults."""
    return ModelMetadata(
        provider=provider,
        name=name,
        icon=icon,
        tool_calling=tool_calling,
        reasoning=reasoning,
        search=search,
        preview=preview,
        not_supported=not_supported,
        deprecated=deprecated,
        default=default,
        model_type=model_type,
        created=created,
    )


LIVE_MODEL_PROVIDERS: list[str] = ["Ollama", "IBM WatsonX", "Vercel AI Gateway", "OpenRouter"]

# Live only with a custom endpoint configured; empty live fetch keeps the static catalog.
CONDITIONAL_LIVE_MODEL_PROVIDERS: list[str] = ["OpenAI", "Azure AI Foundry"]

# Catalog defaults are suggestions only; users must explicitly enable deployment names.
EXPLICIT_ENABLE_ONLY_PROVIDERS: frozenset[str] = frozenset({"Azure AI Foundry"})

# Provider metadata configuration
# Defines the variables (credentials, URLs, etc.) required for each model provider
#
# Variable attributes (top-level - for UI settings screen):
#   - variable_name: Display name for the variable
#   - variable_key: Environment variable key name
#   - description: Description shown in UI settings
#   - required: Whether the variable is required in the UI settings screen
#   - is_secret: Whether the variable contains sensitive data (will be encrypted)
#   - is_list: Whether the variable accepts multiple values
#   - options: List of predefined options for the variable
#   - langchain_param: The parameter name used when instantiating the LangChain class
#   - is_header: If True, the value is forwarded as an HTTP header (via
#                ChatOpenAI's ``default_headers``) instead of as a constructor
#                kwarg. Used for OpenRouter attribution headers.
#   - header_name: HTTP header name to use when ``is_header`` is True
#                  (e.g. "HTTP-Referer", "X-Title").
#
# Variable attributes (component_metadata - for component inputs):
#   - mapping_field: The component input field name that this variable maps to
#   - required: Whether the variable is required in components (False = falls back to env var)
#   - advanced: Whether to show the variable in the advanced section of components
#   - info: Help text/description shown in the component input
# Omit ``component_metadata`` entirely for variables that exist only as global
# settings (no per-component input). The OpenRouter Site URL / App Name
# attribution headers use this pattern.
#
MODEL_PROVIDER_METADATA: dict[str, Any] = {
    "OpenAI": {
        "provider_id": "openai",
        "icon": "OpenAI",
        "max_tokens_field_name": "max_tokens",
        "variables": [
            {
                "variable_name": "OpenAI API Key",
                "variable_key": "OPENAI_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "api_key",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to OPENAI_API_KEY environment variable",
                },
            },
            {
                "variable_name": "OpenAI Base URL",
                "variable_key": "OPENAI_BASE_URL",
                "description": (
                    "Optional. Point to an OpenAI-compatible server "
                    "(e.g. vLLM, LM Studio, LiteLLM). Leave empty for api.openai.com."
                ),
                "required": False,
                "is_secret": False,
                "is_list": False,
                "options": [],
                "langchain_param": "base_url",
            },
        ],
        "api_docs_url": "https://platform.openai.com/docs/overview",
        "mapping": {
            "model_class": "ChatOpenAI",
            "model_param": "model",
        },
    },
    "Anthropic": {
        "provider_id": "anthropic",
        "icon": "Anthropic",
        "max_tokens_field_name": "max_tokens",
        "variables": [
            {
                "variable_name": "Anthropic API Key",
                "variable_key": "ANTHROPIC_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "api_key",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to ANTHROPIC_API_KEY environment variable",
                },
            }
        ],
        "api_docs_url": "https://console.anthropic.com/docs",
        "mapping": {
            "model_class": "ChatAnthropic",
            "model_param": "model",
        },
    },
    "Google Generative AI": {
        "provider_id": "google-generative-ai",
        "icon": "GoogleGenerativeAI",
        "max_tokens_field_name": "max_output_tokens",
        "variables": [
            {
                "variable_name": "Google API Key",
                "variable_key": "GOOGLE_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "google_api_key",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to GOOGLE_API_KEY environment variable",
                },
            }
        ],
        "api_docs_url": "https://aistudio.google.com/app/apikey",
        "mapping": {
            "model_class": "ChatGoogleGenerativeAIFixed",
            "model_param": "model",
        },
    },
    "Ollama": {
        "provider_id": "ollama",
        "icon": "Ollama",
        "max_tokens_field_name": "max_tokens",
        "variables": [
            {
                "variable_name": "Ollama Base URL",
                "variable_key": "OLLAMA_BASE_URL",
                "required": True,
                "is_secret": False,
                "is_list": False,
                "options": [],
                "langchain_param": "base_url",
                "component_metadata": {
                    "mapping_field": "ollama_base_url",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to OLLAMA_BASE_URL environment variable",
                },
            }
        ],
        "api_docs_url": "https://ollama.com/",
        "mapping": {
            "model_class": "ChatOllama",
            "model_param": "model",
        },
    },
    "Groq": {
        "provider_id": "groq",
        "icon": "Groq",
        "max_tokens_field_name": "max_tokens",
        "variables": [
            {
                "variable_name": "Groq API Key",
                "variable_key": "GROQ_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "api_key",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to GROQ_API_KEY environment variable",
                },
            }
        ],
        "api_docs_url": "https://console.groq.com/docs/overview",
        "mapping": {
            "model_class": "ChatGroq",
            "model_param": "model",
        },
    },
    "Azure OpenAI": {
        "provider_id": "azure-openai",
        "icon": "Azure",
        "max_tokens_field_name": "max_tokens",
        "variables": [
            {
                "variable_name": "Azure OpenAI API Key",
                "variable_key": "AZURE_OPENAI_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "api_key",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to AZURE_OPENAI_API_KEY environment variable",
                },
            }
        ],
        "api_docs_url": "https://learn.microsoft.com/en-us/azure/ai-services/openai/",
        "mapping": {
            "model_class": "AzureChatOpenAI",
            "model_param": "model",
        },
    },
    "Azure AI Foundry": {
        "provider_id": "azure-ai-foundry",
        "icon": "Azure",
        "max_tokens_field_name": "max_tokens",
        "variables": [
            {
                "variable_name": "Azure AI Foundry API Key",
                "variable_key": "AZURE_AI_FOUNDRY_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "credential",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to AZURE_AI_FOUNDRY_API_KEY environment variable",
                },
            },
            {
                "variable_name": "Azure AI Foundry Endpoint",
                "variable_key": "AZURE_AI_FOUNDRY_ENDPOINT",
                "description": (
                    "OpenAI-compatible endpoint from the Foundry portal (Get endpoint). "
                    "Example: https://<resource>.services.ai.azure.com/openai/v1. "
                    "Enable models using your portal deployment names (not catalog model IDs)."
                ),
                "required": True,
                "is_secret": False,
                "is_list": False,
                "options": [],
                "langchain_param": "endpoint",
            },
            {
                "variable_name": "Azure AI Foundry API Version",
                "variable_key": "AZURE_AI_FOUNDRY_API_VERSION",
                "description": (
                    "Optional. api-version used for the deployments listing that powers "
                    "live model discovery. Leave empty for the default "
                    "(2023-03-15-preview)."
                ),
                "required": False,
                "is_secret": False,
                "is_list": False,
                "options": [],
                # No langchain_param / component_metadata: consumed by live discovery
                # only — the OpenAI-compatible inference endpoint takes no api-version,
                # so this must never reach the chat/embedding constructors.
            },
        ],
        "api_docs_url": "https://learn.microsoft.com/en-us/azure/foundry/how-to/develop/langchain-models",
        "mapping": {
            "model_class": "AzureAIOpenAIApiChatModel",
            "model_param": "model",
        },
    },
    "IBM WatsonX": {
        "provider_id": "ibm-watsonx",
        "aliases": ["IBM watsonx.ai"],
        "icon": "WatsonxAI",
        "max_tokens_field_name": "max_tokens",
        "variables": [
            {
                "variable_name": "API Key",
                "variable_key": "WATSONX_APIKEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "apikey",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to WATSONX_APIKEY environment variable",
                },
            },
            {
                "variable_name": "Project ID",
                "variable_key": "WATSONX_PROJECT_ID",
                "required": True,
                "is_secret": False,
                "is_list": False,
                "options": [],
                "langchain_param": "project_id",
                "component_metadata": {
                    "mapping_field": "project_id",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to WATSONX_PROJECT_ID environment variable",
                },
            },
            {
                "variable_name": "Endpoint URL",
                "variable_key": "WATSONX_URL",
                "required": True,
                "is_secret": False,
                "is_list": False,
                "combobox": True,
                "options": [
                    "https://us-south.ml.cloud.ibm.com",
                    "https://eu-de.ml.cloud.ibm.com",
                    "https://eu-gb.ml.cloud.ibm.com",
                    "https://au-syd.ml.cloud.ibm.com",
                    "https://jp-tok.ml.cloud.ibm.com",
                    "https://ca-tor.ml.cloud.ibm.com",
                ],
                "langchain_param": "url",
                "component_metadata": {
                    "mapping_field": "base_url_ibm_watsonx",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to WATSONX_URL environment variable",
                },
            },
        ],
        "api_docs_url": "https://www.ibm.com/products/watsonx",
        "mapping": {
            "model_class": "ChatWatsonx",
            "model_param": "model_id",
        },
    },
    "Vercel AI Gateway": {
        "provider_id": "vercel_ai_gateway",
        "icon": "Vercel AI Gateway",
        "max_tokens_field_name": "max_tokens",
        "base_url": "https://vercel_ai_gateway.ai/api/v1",
        "variables": [
            {
                "variable_name": "Vercel AI Gateway API Key",
                "variable_key": "AI_GATEWAY_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "api_key",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to AI_GATEWAY_API_KEY environment variable",
                },
            },
            {
                "variable_name": "Site URL",
                "variable_key": "OPENROUTER_SITE_URL",
                "required": False,
                "is_secret": False,
                "is_list": False,
                "options": [],
                "is_header": True,
                "header_name": "HTTP-Referer",
                "description": "Optional. Sent as the HTTP-Referer header for Vercel AI Gateway attribution.",
            },
            {
                "variable_name": "App Name",
                "variable_key": "OPENROUTER_APP_NAME",
                "required": False,
                "is_secret": False,
                "is_list": False,
                "options": [],
                "is_header": True,
                "header_name": "X-Title",
                "description": "Optional. Sent as the X-Title header for Vercel AI Gateway attribution.",
            },
        ],
        "api_docs_url": "https://vercel_ai_gateway.ai/docs",
        "mapping": {
            "model_class": "ChatOpenAI",
            "model_param": "model",
        },
    },
    "OpenRouter": {
        "provider_id": "openrouter",
        "icon": "OpenRouter",
        "max_tokens_field_name": "max_tokens",
        "base_url": "https://openrouter.ai/api/v1",
        "variables": [
            {
                "variable_name": "OpenRouter API Key",
                "variable_key": "OPENROUTER_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
                "langchain_param": "api_key",
                "component_metadata": {
                    "mapping_field": "api_key",
                    "required": False,
                    "advanced": True,
                    "info": "Falls back to OPENROUTER_API_KEY environment variable",
                },
            },
            {
                "variable_name": "Site URL",
                "variable_key": "OPENROUTER_SITE_URL",
                "required": False,
                "is_secret": False,
                "is_list": False,
                "options": [],
                "is_header": True,
                "header_name": "HTTP-Referer",
                "description": "Optional. Sent as the HTTP-Referer header for OpenRouter attribution.",
            },
            {
                "variable_name": "App Name",
                "variable_key": "OPENROUTER_APP_NAME",
                "required": False,
                "is_secret": False,
                "is_list": False,
                "options": [],
                "is_header": True,
                "header_name": "X-Title",
                "description": "Optional. Sent as the X-Title header for OpenRouter attribution.",
            },
        ],
        "api_docs_url": "https://openrouter.ai/docs",
        "mapping": {
            "model_class": "ChatOpenAI",
            "model_param": "model",
        },
    },
    "Perplexity": {
        "provider_id": "perplexity",
        "icon": "Perplexity",
        "variables": [
            {
                "variable_name": "Perplexity API Key",
                "variable_key": "PERPLEXITY_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
            }
        ],
        "api_docs_url": "https://docs.perplexity.ai/docs/decisions/quickstart",
        "mapping": {},
    },
    "TypeSafe": {
        "provider_id": "typesafe",
        "icon": "Bot",
        "variables": [
            {
                "variable_name": "TypeSafe API Key",
                "variable_key": "TYPESAFE_API_KEY",
                "required": True,
                "is_secret": True,
                "is_list": False,
                "options": [],
            }
        ],
        "api_docs_url": "https://docs.typesafe.ai/api",
        "mapping": {},
    },
}


def get_provider_param_mapping(provider: str) -> dict[str, str]:
    """Get parameter mapping for a provider.

    Builds the mapping from the provider's variables using their langchain_param values.
    Returns dict with keys like: model_class, model_param, and dynamically built param mappings.

    Args:
        provider: The provider name (e.g., "OpenAI", "Anthropic", "IBM WatsonX")

    Returns:
        Dict containing parameter mappings for the provider.
        Returns empty dict if provider is not found.
    """
    metadata = MODEL_PROVIDER_METADATA.get(provider, {})
    if not metadata:
        return {}

    # Start with the base mapping (model_class, model_param)
    result = dict(metadata.get("mapping", {}))

    # Build param mappings from variables using component_metadata.mapping_field
    for var in metadata.get("variables", []):
        component_meta = var.get("component_metadata", {})
        mapping_field = component_meta.get("mapping_field")
        langchain_param = var.get("langchain_param")

        if mapping_field and langchain_param:
            # Create the param key based on the mapping_field type
            if "api_key" in mapping_field:
                result["api_key_param"] = langchain_param
            elif "url" in mapping_field.lower() or "base_url" in mapping_field.lower():
                # Distinguish between different URL types
                if "ollama" in mapping_field.lower():
                    result["base_url_param"] = langchain_param
                elif "watsonx" in mapping_field.lower() or provider == "IBM WatsonX":
                    result["url_param"] = langchain_param
                else:
                    result["base_url_param"] = langchain_param
            elif "project_id" in mapping_field:
                result["project_id_param"] = langchain_param

    return result
