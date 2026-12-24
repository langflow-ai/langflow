"""The Assistant's shipped flows must build when custom components are disabled.

``LANGFLOW_ALLOW_CUSTOM_COMPONENTS=false`` only lets component code that matches a
server template run, so every node in a shipped flow has to be a built-in component.
"""

import json
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest
from lfx.utils.flow_validation import ensure_component_hash_lookups_loaded, validate_flow_for_current_settings

_FLOWS_DIR = Path(__file__).parents[4] / "base" / "langflow" / "agentic" / "flows"
_SHIPPED_FLOWS = sorted(_FLOWS_DIR.glob("*.json"))


def test_the_shipped_flows_are_found() -> None:
    assert {path.name for path in _SHIPPED_FLOWS} >= {"LangflowAssistant.json", "TranslationFlow.json"}


@pytest.mark.parametrize("flow_path", _SHIPPED_FLOWS, ids=lambda path: path.name)
async def test_a_shipped_flow_passes_the_custom_component_policy_when_custom_code_is_off(flow_path: Path) -> None:
    await ensure_component_hash_lookups_loaded(force=True)
    restricted = SimpleNamespace(allow_custom_components=False, block_code_interpreter_components=False)
    flow_data = json.loads(flow_path.read_text(encoding="utf-8"))["data"]

    validate_flow_for_current_settings(flow_data, settings=restricted)


@pytest.mark.parametrize("flow_path", _SHIPPED_FLOWS, ids=lambda path: path.name)
async def test_every_shipped_flow_node_matches_the_component_index_without_substitution(flow_path: Path) -> None:
    await ensure_component_hash_lookups_loaded(force=True)
    strict = SimpleNamespace(
        allow_custom_components=False,
        substitute_outdated_component_code=False,
        block_code_interpreter_components=False,
    )
    flow_data = json.loads(flow_path.read_text(encoding="utf-8"))["data"]

    validate_flow_for_current_settings(flow_data, settings=strict)


@pytest.mark.parametrize("flow_path", _SHIPPED_FLOWS, ids=lambda path: path.name)
def test_a_shipped_flow_has_no_edited_nodes(flow_path: Path) -> None:
    flow_data = json.loads(flow_path.read_text(encoding="utf-8"))["data"]
    edited = [node["id"] for node in flow_data["nodes"] if node.get("data", {}).get("node", {}).get("edited")]
    assert edited == []


@pytest.mark.parametrize("flow_path", _SHIPPED_FLOWS, ids=lambda path: path.name)
def test_every_shipped_flow_node_embeds_the_current_component_source(flow_path: Path) -> None:
    # The component index can lag the source in a PR, so compare against the module file itself.
    flow_data = json.loads(flow_path.read_text(encoding="utf-8"))["data"]
    stale = []
    for node in flow_data["nodes"]:
        node_info = node.get("data", {}).get("node", {})
        module_name = node_info.get("metadata", {}).get("module", "").rpartition(".")[0]
        if not module_name:
            continue
        source = Path(import_module(module_name).__file__).read_text(encoding="utf-8")
        if node_info["template"]["code"]["value"] != source:
            stale.append(node["id"])

    assert stale == [], (
        f"{flow_path.name} embeds outdated component code in {stale}; "
        "regenerate it with `LFX_DEV=1 uv run python scripts/ci/update_starter_projects.py`"
    )


def test_the_assistant_keyword_search_node_runs_the_built_in_component_code() -> None:
    from lfx.components.processing import dataframe_keyword_search

    flow_data = json.loads((_FLOWS_DIR / "LangflowAssistant.json").read_text(encoding="utf-8"))["data"]
    [node] = [node for node in flow_data["nodes"] if node["data"]["type"] == "DataFrameKeywordSearch"]
    assert node["data"]["node"]["template"]["code"]["value"] == Path(dataframe_keyword_search.__file__).read_text(
        encoding="utf-8"
    )
