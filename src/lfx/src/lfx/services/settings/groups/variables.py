from pydantic import BaseModel, Field, ValidationInfo, field_validator

from lfx.services.settings.constants import AGENTIC_VARIABLES, VARIABLES_TO_GET_FROM_ENVIRONMENT


class VariablesSettings(BaseModel):
    """Global variable store, environment-variable bridge, and experimental feature toggles."""

    variable_store: str = "db"
    """The store can be 'db' or 'kubernetes'."""

    fallback_to_env_var: bool = True
    """If set to True, Global Variables set in the UI will fallback to a environment variable
    with the same name in case Langflow fails to retrieve the variable value."""

    store_environment_variables: bool = True
    """Whether to store environment variables as Global Variables in the database."""

    deployment_typed_variables_enabled: bool = False
    """Emit v7 deployment variable declarations. Enable only after deployment readers
    enforce the declared kind and refuse activation when a kind is unresolved."""

    # Agentic Experience
    agentic_experience: bool = True
    """Whether the Langflow Assistant is available. On by default: it is the primary way into
    the product, so requiring opt-in would hide the main entry point behind an env var.

    Set it to False to turn the Assistant off for a deployment -- an operator who does not want
    LLM-authored component code running on their server. That withholds the assistant's
    code-generating endpoints under ``/api/v1/agentic`` (404), the ``run_assistant`` MCP tool,
    the seeding of the assistant's built-in flows, and the per-user agentic global variables.
    It does NOT withhold the rest of the MCP toolkit at ``/api/v1/agentic/mcp``, whose tools are
    REST calls the API already authorizes. Note this is not the control over in-process code
    execution -- that is ``allow_custom_components``, which applies to the Assistant and to
    hand-written custom components alike.
    """

    assistant_max_message_length: int = Field(default=2000, ge=1)
    """Maximum length, in characters, of a single message sent to the Langflow Assistant.

    Enforced server-side on the assistant API entry points and mirrored to the UI through
    ``/api/v1/config`` so the composer and the API agree on one number -- a UI cap below the
    server's would silently truncate the prompt before it is ever sent. Raise it for
    deployments whose users paste specs or schemas into the composer; the cost of a turn grows
    with it, which is why it is capped at all.
    """

    variables_to_get_from_environment: list[str] = VARIABLES_TO_GET_FROM_ENVIRONMENT
    """List of environment variables to get from the environment and store in the database."""

    # Developer API
    developer_api_enabled: bool = True
    """Gates the v2 Workflow API. Enabled by default (the API is GA); set to False to disable it
    so callers get a 403 and new users cannot reach ``/api/v2/workflows``."""

    @field_validator("variables_to_get_from_environment", mode="before")
    @classmethod
    def set_variables_to_get_from_environment(cls, value, info: ValidationInfo):
        if isinstance(value, str):
            value = value.split(",")

        # The environment source already splits on commas without trimming, so "A, B" arrives as
        # ["A", " B"] and "" as [""]. Names are looked up verbatim in os.environ, so strip them
        # and drop the empty entries.
        names = []
        for name in value:
            stripped = name.strip() if isinstance(name, str) else name
            if stripped != "":
                names.append(stripped)
        value = names

        result = list(set(VARIABLES_TO_GET_FROM_ENVIRONMENT + value))

        if info.data.get("agentic_experience", True):
            result.extend(AGENTIC_VARIABLES)

        return list(set(result))
