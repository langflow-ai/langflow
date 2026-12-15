"""read_file text encodings and list_models honoring the models the user turned on or off."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from lfx.mcp.server import client_scope

from tests.unit.mcp.fake_langflow import FakeLangflow, Request, api_error

if TYPE_CHECKING:
    from collections.abc import Callable

    from lfx.mcp.client import LangflowAPIError

FILE = "66666666-6666-4666-8666-666666666666"
FILES_API = "/api/v2/files"
ENABLED_MODELS = "/models/enabled_models"


@pytest.fixture
def fake() -> FakeLangflow:
    return FakeLangflow()


async def test_read_file_decodes_a_windows_1252_csv_and_names_the_encoding(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import read_file

    csv = "Café;42\r\nCrème brûlée;7\r\n"
    fake.on("GET", f"{FILES_API}/{FILE}", (csv.encode("cp1252"), "text/csv"))
    async with client_scope(fake):
        result = await read_file(FILE)

    assert result["text"] == csv
    assert result["encoding"] == "cp1252"


async def test_read_file_keeps_utf8_when_the_read_window_cuts_a_character_in_half(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import read_file

    window = 8192
    head = "Café".encode()
    body = head + b"a" * (window - len(head) - 1) + "é tail".encode()
    fake.on("GET", f"{FILES_API}/{FILE}", (body, "text/csv"))
    async with client_scope(fake):
        result = await read_file(FILE, max_chars=4)

    assert fake.sent("GET", f"{FILES_API}/{FILE}")[0].params == {"max_bytes": window}
    assert result["text"] == "Café"
    assert "encoding" not in result
    assert result["next_offset"] == 4


async def test_read_file_leaves_plain_utf8_unchanged(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.files import read_file

    fake.on("GET", f"{FILES_API}/{FILE}", ("Café;42\r\n".encode(), "text/csv"))
    async with client_scope(fake):
        result = await read_file(FILE)

    assert result["text"] == "Café;42\r\n"
    assert "encoding" not in result


def _provider(name: str, *models: str, configured: bool = True) -> dict[str, Any]:
    return {
        "provider": name,
        "is_configured": configured,
        "models": [{"model_name": model, "metadata": {"tool_calling": True, "default": True}} for model in models],
    }


def _switches(by_provider: dict[str, dict[str, bool]], model_type: str = "llm") -> dict[str, Any]:
    return {
        "enabled_models": by_provider,
        "enabled_models_by_type": {provider: {model_type: models} for provider, models in by_provider.items()},
    }


def _names(result: dict[str, Any], provider: str) -> list[str]:
    entry = next(entry for entry in result["providers"] if entry["provider"] == provider)
    return [model["name"] for model in entry["models"]]


async def test_list_models_drops_a_model_the_user_turned_off(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_models

    fake.on("GET", "/models", [_provider("Anthropic", "claude-sonnet", "claude-haiku")])
    fake.on("GET", ENABLED_MODELS, _switches({"Anthropic": {"claude-sonnet": True, "claude-haiku": False}}))
    async with client_scope(fake):
        result = await list_models()

    assert _names(result, "Anthropic") == ["claude-sonnet"]


async def test_list_models_keeps_a_model_the_user_turned_on(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_models

    catalog = [_provider("Anthropic", "claude-sonnet", "claude-opus")]
    fake.on("GET", "/models", lambda request: [] if "provider" in request.params else catalog)
    fake.on("GET", ENABLED_MODELS, _switches({"Anthropic": {"claude-sonnet": False, "claude-opus": True}}))
    async with client_scope(fake):
        result = await list_models(provider="anthropic")

    assert _names(result, "Anthropic") == ["claude-opus"]
    assert len(fake.sent("GET", ENABLED_MODELS)) == 1


async def test_list_models_takes_the_default_rule_from_the_server_map(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_models

    fake.on(
        "GET",
        "/models",
        [
            _provider("Anthropic", "claude-sonnet", "claude-unlisted"),
            _provider("Azure AI Foundry", "gpt-4o", "my-deployment"),
        ],
    )
    fake.on(
        "GET",
        ENABLED_MODELS,
        _switches(
            {
                "Anthropic": {"claude-sonnet": True},
                "Azure AI Foundry": {"gpt-4o": False, "my-deployment": True},
            }
        ),
    )
    async with client_scope(fake):
        result = await list_models()

    assert _names(result, "Anthropic") == ["claude-sonnet"]
    assert _names(result, "Azure AI Foundry") == ["my-deployment"]


async def test_list_models_reads_the_map_of_the_requested_model_type(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_models

    fake.on("GET", "/models", [_provider("OpenAI", "shared-name"), _provider("Untracked", "kept")])
    fake.on(
        "GET",
        ENABLED_MODELS,
        {
            "enabled_models": {"OpenAI": {"shared-name": True}},
            "enabled_models_by_type": {"OpenAI": {"llm": {"shared-name": False}, "embeddings": {"shared-name": True}}},
        },
    )
    async with client_scope(fake):
        result = await list_models()

    assert _names(result, "OpenAI") == []
    assert _names(result, "Untracked") == ["kept"]


async def test_list_models_keeps_every_configured_embedding_model(fake: FakeLangflow) -> None:
    """The server marks embedding models off by default, and a knowledge base accepts any configured one."""
    from lfx.mcp.tools.catalog import list_models

    fake.on("GET", "/models", [_provider("OpenAI", "text-embedding-3-small")])
    fake.on("GET", ENABLED_MODELS, _switches({"OpenAI": {"text-embedding-3-small": False}}, model_type="embeddings"))
    async with client_scope(fake):
        result = await list_models(model_type="embeddings")

    assert _names(result, "OpenAI") == ["text-embedding-3-small"]


async def test_list_models_lists_every_model_of_a_provider_not_set_up_yet(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.catalog import list_models

    fake.on("GET", "/models", [_provider("Ollama", "llama3", configured=False)])
    fake.on("GET", ENABLED_MODELS, _switches({"Ollama": {"llama3": False}}))
    async with client_scope(fake):
        result = await list_models(configured_only=False)

    assert _names(result, "Ollama") == ["llama3"]


def _connection_refused(_: Request) -> None:
    msg = "Could not connect to Langflow"
    raise RuntimeError(msg)


@pytest.mark.parametrize("failure", [api_error(500), _connection_refused], ids=["http-500", "connection"])
async def test_list_models_keeps_its_list_when_the_enabled_models_call_fails(
    fake: FakeLangflow, failure: LangflowAPIError | Callable[[Request], None]
) -> None:
    from lfx.mcp.tools.catalog import list_models

    fake.on("GET", "/models", [_provider("Anthropic", "claude-sonnet", "claude-haiku")])
    fake.on("GET", ENABLED_MODELS, failure)
    async with client_scope(fake):
        result = await list_models()

    assert _names(result, "Anthropic") == ["claude-sonnet", "claude-haiku"]
