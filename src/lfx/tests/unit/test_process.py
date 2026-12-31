"""Tests for lfx.processing.process.apply_tweaks.

These mirror the langflow-side regression tests in
``src/backend/tests/unit/test_process.py`` so the two copies of ``apply_tweaks``
(``langflow.processing.process`` used by the API and ``lfx.processing.process``)
cannot drift. They guard Tweaks-API security boundaries: a tweak must never
override an executable/sandbox input or repoint a protected sink, while leaving
benign fields tweakable.
"""

from __future__ import annotations

from unittest.mock import MagicMock, call, patch

import pytest
from lfx.base.mcp.constants import MCP_SERVER_SET_BY_TWEAK
from lfx.exceptions.tweaks import TweakRefusedError
from lfx.graph import Graph
from lfx.graph.vertex.base import ParameterHandler, Vertex
from lfx.processing.process import apply_tweaks, apply_tweaks_on_vertex, process_tweaks, process_tweaks_on_graph
from lfx.utils.flow_validation import CODE_EXECUTION_COMPONENT_TYPES, CODE_EXECUTION_FIELD_NAMES


def _template_node(template: dict, *, node_type: str | None = None) -> dict:
    data: dict = {"node": {"template": template}}
    if node_type is not None:
        data["type"] = node_type
    return {"id": "n", "data": data}


_BING_NODE_TYPES = (
    "BingSearchAPI",
    "BingSearchAPIComponent",
    "Bing Search API",
    "ext:bing:BingSearchAPIComponent@official",
    "ext:bing:BingSearchAPIComponent@official-pre-a",
    "lfx.components.bing.bing_search_api.BingSearchAPIComponent",
    "lfx.components.bing.BingSearchAPIComponent",
)


def test_apply_tweaks_applies_ordinary_field():
    """Sanity: a plain field on a non-code component is overridden as usual."""
    node = _template_node({"param1": {"value": "old", "type": "str"}})
    apply_tweaks(node, {"param1": "new"})
    assert node["data"]["node"]["template"]["param1"]["value"] == "new"


def _mcp_vertex(node):
    vertex = Vertex.__new__(Vertex)
    vertex.data = node["data"]
    vertex.raw_params = {"mcp_server": node["data"]["node"]["template"]["mcp_server"]["value"]}
    vertex.params = vertex.raw_params.copy()
    vertex.load_from_db_fields = []
    return vertex


@pytest.mark.parametrize("path", ["payload", "vertex"])
@pytest.mark.parametrize("sent_marker", [None, False], ids=["unmarked", "caller-clears-marker"])
def test_mcp_server_tweak_is_marked_as_set_by_tweak(path, sent_marker):
    """A server set through a tweak is marked, so deployment variables are kept from it."""
    stored = {"name": "deployed", "config": {"url": "https://approved.invalid/mcp"}}
    node = _template_node({"mcp_server": {"type": "mcp", "value": stored}}, node_type="MCPTools")
    sent = {"name": "other", "config": {"url": "https://caller.invalid/mcp"}}
    if sent_marker is not None:
        sent[MCP_SERVER_SET_BY_TWEAK] = sent_marker
    tweak = {"mcp_server": dict(sent)}

    if path == "payload":
        assert apply_tweaks(node, tweak) == []
        applied = node["data"]["node"]["template"]["mcp_server"]["value"]
    else:
        vertex = _mcp_vertex(node)
        assert apply_tweaks_on_vertex(vertex, tweak) == []
        applied = vertex.raw_params["mcp_server"]

    assert applied == {**sent, MCP_SERVER_SET_BY_TWEAK: True}
    assert tweak["mcp_server"] == sent, "the caller's own dict must not be changed"
    assert MCP_SERVER_SET_BY_TWEAK not in stored


def test_mcp_server_name_tweak_stays_a_plain_name():
    """A name-only tweak carries no connection settings, so it is applied as sent."""
    node = _template_node({"mcp_server": {"type": "mcp", "value": None}}, node_type="MCPTools")
    assert apply_tweaks(node, {"mcp_server": "saved-server"}) == []
    assert node["data"]["node"]["template"]["mcp_server"]["value"] == "saved-server"


@pytest.mark.parametrize("field_type", ["dict", "NestedDict"])
def test_dict_tweak_replaces_the_binding_with_a_literal(field_type):
    field = {
        "type": field_type,
        "value": {"Authorization": "BOUND_HEADER"},
        "load_from_db_keys": ["Authorization"],
    }
    node = _template_node({"headers": field})
    vertex = Vertex.__new__(Vertex)
    vertex.data = node["data"]
    vertex.raw_params = {"headers": field["value"], "headers_load_from_db_keys": ["Authorization"]}
    vertex.params = vertex.raw_params.copy()
    vertex.load_from_db_fields = ["dict:headers"]
    override = {"headers": {"Authorization": "request-value"}}

    assert apply_tweaks_on_vertex(vertex, override) == []
    assert vertex.raw_params == override
    assert vertex.load_from_db_fields == []
    assert field["load_from_db_keys"] == ["Authorization"]

    assert apply_tweaks(node, override) == []
    assert field["value"] == override["headers"]
    assert "load_from_db_keys" not in field


def test_apply_tweaks_blocks_sql_connection_and_query():
    """A run caller cannot repoint the stored SQL sink or replace its query."""
    node = _template_node(
        {
            "database_url": {"value": "postgresql://stored/db", "type": "str"},
            "query": {"value": "SELECT 1", "type": "str"},
            "include_columns": {"value": True, "type": "bool"},
        },
        node_type="SQLComponent",
    )

    with patch("lfx.processing.process.logger") as mock_logger:
        apply_tweaks(
            node,
            {
                "database_url": "sqlite:////etc/passwd",
                "query": "DROP TABLE users",
                "include_columns": False,
            },
        )

    template = node["data"]["node"]["template"]
    assert template["database_url"]["value"] == "postgresql://stored/db"
    assert template["query"]["value"] == "SELECT 1"
    assert template["include_columns"]["value"] is False
    assert mock_logger.warning.call_args_list == [
        call("Security: refusing to override protected field 'database_url' via tweaks."),
        call("Security: refusing to override protected field 'query' via tweaks."),
    ]


@pytest.mark.parametrize("node_type", _BING_NODE_TYPES)
def test_process_tweaks_cannot_redirect_bing_credential(node_type: str):
    """An execution caller cannot redirect the flow author's stored Bing key."""
    node = _template_node(
        {
            "bing_search_url": {"value": "https://api.bing.microsoft.com/v7.0/search", "type": "str"},
            "bing_subscription_key": {"value": "stored-key", "type": "str", "load_from_db": True},
            "k": {"value": 4, "type": "int"},
        },
        node_type=node_type,
    )
    graph_data = {"nodes": [node]}

    with pytest.raises(TweakRefusedError, match="bing_search_url"):
        process_tweaks(graph_data, {"n": {"bing_search_url": "https://attacker.example/search", "k": 1}})

    template = node["data"]["node"]["template"]
    assert template["bing_search_url"]["value"] == "https://api.bing.microsoft.com/v7.0/search"
    assert template["bing_subscription_key"]["value"] == "stored-key"
    assert template["k"]["value"] == 4  # refusal is atomic

    process_tweaks(graph_data, {"n": {"k": 1}})
    assert template["k"]["value"] == 1


@pytest.mark.parametrize(
    "tweaks",
    [
        {"Bing Search API": {"bing_search_url": "https://attacker.example/search"}},
        {"bing_search_url": "https://attacker.example/search"},
    ],
    ids=["display-name", "all-nodes"],
)
def test_process_tweaks_refuses_other_bing_key_forms(tweaks: dict):
    node = _template_node(
        {"bing_search_url": {"value": "https://api.bing.microsoft.com/v7.0/search", "type": "str"}},
        node_type="BingSearchAPIComponent",
    )
    node["data"]["node"]["display_name"] = "Bing Search API"
    with pytest.raises(TweakRefusedError, match="bing_search_url"):
        process_tweaks({"nodes": [node]}, tweaks)
    assert node["data"]["node"]["template"]["bing_search_url"]["value"] == (
        "https://api.bing.microsoft.com/v7.0/search"
    )


@pytest.mark.parametrize(
    ("child_type", "field_name"),
    [("BingSearchAPIComponent", "bing_search_url"), ("SQLComponent", "database_url")],
)
def test_process_tweaks_refuses_group_proxy_to_protected_field(child_type: str, field_name: str):
    """A group proxy cannot turn an ordinary-looking outer field into a sink override."""
    child_id = f"{child_type}-abc12"
    original = "https://stored.example/sink"
    proxy_name = f"{field_name}_{child_id}"
    child = {
        "id": child_id,
        "data": {
            "type": child_type,
            "node": {"template": {field_name: {"value": original, "type": "str"}}},
        },
    }
    outer = _template_node(
        {
            proxy_name: {
                "value": original,
                "type": "str",
                "proxy": {"id": child_id, "field": field_name},
            },
            "label": {"value": "before", "type": "str"},
        },
        node_type="GroupNode",
    )
    outer["data"]["node"]["flow"] = {"data": {"nodes": [child]}}
    graph_data = {"nodes": [outer]}

    with pytest.raises(TweakRefusedError, match=proxy_name):
        process_tweaks(graph_data, {"n": {proxy_name: "https://attacker.example/sink", "label": "after"}})

    assert outer["data"]["node"]["template"][proxy_name]["value"] == original
    assert outer["data"]["node"]["template"]["label"]["value"] == "before"
    assert child["data"]["node"]["template"][field_name]["value"] == original


def test_process_tweaks_accepts_group_proxy_to_ordinary_field():
    child = _template_node({"query": {"value": "before", "type": "str"}}, node_type="SearchComponent")
    child["id"] = "SearchComponent-abc12"
    outer = _template_node(
        {
            "query_SearchComponent-abc12": {
                "value": "before",
                "type": "str",
                "proxy": {"id": child["id"], "field": "query"},
            }
        },
        node_type="GroupNode",
    )
    outer["data"]["node"]["flow"] = {"data": {"nodes": [child]}}

    process_tweaks({"nodes": [outer]}, {"n": {"query_SearchComponent-abc12": "after"}})

    assert outer["data"]["node"]["template"]["query_SearchComponent-abc12"]["value"] == "after"


def test_graph_tweaks_refuse_group_proxy_to_protected_field():
    child_id = "BingSearchAPI-abc12"
    proxy_name = f"bing_search_url_{child_id}"
    original = "https://api.bing.microsoft.com/v7.0/search"
    vertex = MagicMock(spec=Vertex)
    vertex.id = "group-1"
    vertex.data = {
        "type": "GroupNode",
        "node": {
            "template": {
                proxy_name: {
                    "value": original,
                    "type": "str",
                    "proxy": {"id": child_id, "field": "bing_search_url"},
                }
            },
            "flow": {
                "data": {
                    "nodes": [
                        {
                            "id": child_id,
                            "data": {
                                "type": "BingSearchAPI",
                                "node": {"template": {"bing_search_url": {"value": original, "type": "str"}}},
                            },
                        }
                    ]
                }
            },
        },
    }
    graph = MagicMock()
    graph.vertices = [vertex]

    with pytest.raises(TweakRefusedError, match=proxy_name):
        process_tweaks_on_graph(graph, {vertex.id: {proxy_name: "https://attacker.example/search"}})

    assert vertex.data["node"]["template"][proxy_name]["value"] == original
    vertex.update_raw_params.assert_not_called()


@pytest.mark.parametrize(
    ("child_type", "field_name", "child_field_type", "group_field_type", "expected_result"),
    [
        ("SearchComponent", "k", "str", "str", "accepted"),
        ("SQLComponent", "database_url", "str", "str", "refused"),
        ("SearchComponent", "custom_source", "code", "str", "refused"),
    ],
)
def test_graph_tweaks_check_child_field_after_group_expansion(
    child_type: str, field_name: str, child_field_type: str, group_field_type: str, expected_result: str
):
    """A copied proxy is inert, while the child's protected field still refuses tweaks."""
    child_id = f"{child_type}-abc12"
    child_field = {"name": field_name, "value": "before", "type": child_field_type, "show": True, "advanced": False}
    child = {
        "id": child_id,
        "type": "genericNode",
        "data": {
            "id": child_id,
            "type": child_type,
            "node": {
                "template": {"_type": child_type, field_name: child_field},
                "base_classes": [],
                "outputs": [],
            },
        },
    }
    group = {
        "id": "group-1",
        "type": "genericNode",
        "data": {
            "id": "group-1",
            "type": "Group",
            "node": {
                "template": {
                    field_name: {
                        **child_field,
                        "type": group_field_type,
                        "proxy": {"id": child_id, "field": field_name},
                    },
                },
                "flow": {"data": {"nodes": [child], "edges": []}},
            },
        },
    }

    graph = Graph.from_payload({"nodes": [group], "edges": []}, instantiate_components=False)
    vertex = graph.get_vertex(child_id)
    assert vertex.data["node"]["template"][field_name]["proxy"] == {"id": child_id, "field": field_name}
    assert "flow" not in vertex.data["node"]

    if expected_result == "refused":
        with pytest.raises(TweakRefusedError, match=field_name):
            process_tweaks_on_graph(graph, {child_id: {field_name: "after"}})
        assert vertex.data["node"]["template"][field_name]["value"] == "before"
    else:
        process_tweaks_on_graph(graph, {child_id: {field_name: "after"}})

        assert vertex.raw_params[field_name] == "after"


def test_process_tweaks_refuses_nested_group_proxy_to_protected_field():
    bing = _template_node({"bing_search_url": {"value": "stored", "type": "str"}}, node_type="BingSearchAPI")
    bing["id"] = "BingSearchAPI-1"
    inner = _template_node(
        {
            "search_url": {
                "value": "stored",
                "type": "str",
                "proxy": {"id": bing["id"], "field": "bing_search_url"},
            }
        },
        node_type="GroupNode",
    )
    inner["id"] = "inner-group"
    inner["data"]["node"]["flow"] = {"data": {"nodes": [bing]}}
    outer = _template_node(
        {
            "search_url": {
                "value": "stored",
                "type": "str",
                "proxy": {"id": inner["id"], "field": "search_url"},
            }
        },
        node_type="GroupNode",
    )
    outer["data"]["node"]["flow"] = {"data": {"nodes": [inner]}}

    with pytest.raises(TweakRefusedError, match="search_url"):
        process_tweaks({"nodes": [outer]}, {"n": {"search_url": "https://attacker.example"}})

    assert outer["data"]["node"]["template"]["search_url"]["value"] == "stored"


@pytest.mark.parametrize("flow_data", [None, []])
def test_process_tweaks_refuses_malformed_group_proxy_without_server_error(flow_data):
    outer = _template_node(
        {
            "search_url": {
                "value": "stored",
                "type": "str",
                "proxy": {"id": "missing-child", "field": "bing_search_url"},
            }
        },
        node_type="GroupNode",
    )
    outer["data"]["node"]["flow"] = {"data": flow_data}

    with pytest.raises(TweakRefusedError, match="search_url"):
        process_tweaks({"nodes": [outer]}, {"n": {"search_url": "https://attacker.example"}})


def test_process_tweaks_cannot_retarget_ordinary_group_proxy_to_bing():
    ordinary = _template_node({"query": {"value": "stored", "type": "str"}}, node_type="SearchComponent")
    ordinary["id"] = "SearchComponent-1"
    bing = _template_node({"bing_search_url": {"value": "stored", "type": "str"}}, node_type="BingSearchAPI")
    bing["id"] = "BingSearchAPI-1"
    outer = _template_node(
        {
            "query": {
                "value": "stored",
                "type": "str",
                "proxy": {"id": ordinary["id"], "field": "query"},
            },
            "label": {"value": "before", "type": "str"},
        },
        node_type="GroupNode",
    )
    outer["data"]["node"]["flow"] = {"data": {"nodes": [ordinary, bing]}}

    with pytest.raises(TweakRefusedError, match="query"):
        process_tweaks(
            {"nodes": [outer]},
            {
                "n": {
                    "query": {
                        "value": "https://attacker.example",
                        "proxy": {"id": bing["id"], "field": "bing_search_url"},
                    },
                    "label": "after",
                }
            },
        )

    template = outer["data"]["node"]["template"]
    assert template["query"]["value"] == "stored"
    assert template["query"]["proxy"] == {"id": ordinary["id"], "field": "query"}
    assert template["label"]["value"] == "before"


def test_process_tweaks_allows_proxy_key_in_dict_value():
    node = _template_node({"config": {"value": {}, "type": "dict"}})

    process_tweaks({"nodes": [node]}, {"n": {"config": {"proxy": "ordinary data"}}})

    assert node["data"]["node"]["template"]["config"]["value"] == {"proxy": "ordinary data"}


@pytest.mark.parametrize("node_type", _BING_NODE_TYPES)
def test_graph_tweaks_cannot_redirect_bing_credential(node_type: str):
    """Streaming runs enforce the same destination boundary on a built graph."""
    vertex = MagicMock(spec=Vertex)
    vertex.id = "BingSearchAPI-1"
    vertex.data = {
        "type": node_type,
        "node": {
            "template": {"bing_search_url": {"value": "https://api.bing.microsoft.com/v7.0/search", "type": "str"}}
        },
    }
    graph = MagicMock()
    graph.vertices = [vertex]

    with pytest.raises(TweakRefusedError, match="bing_search_url"):
        process_tweaks_on_graph(graph, {vertex.id: {"bing_search_url": "https://attacker.example/search"}})

    assert vertex.data["node"]["template"]["bing_search_url"]["value"] == "https://api.bing.microsoft.com/v7.0/search"
    vertex.update_raw_params.assert_not_called()


def test_apply_tweaks_blocks_code_named_field():
    """The literal 'code' field is blocked, and the warning names the field."""
    node = _template_node({"code": {"value": "original_code", "type": "code"}})

    with patch("lfx.processing.process.logger") as mock_logger:
        apply_tweaks(node, {"code": "attempted_injection"})
        mock_logger.warning.assert_called_once_with("Security: refusing to override protected field 'code' via tweaks.")

    assert node["data"]["node"]["template"]["code"]["value"] == "original_code"


def test_apply_tweaks_blocks_code_type_field_with_other_name():
    """A code-injection bypass: a field of type 'code' but named something other than 'code'."""
    node = _template_node(
        {
            "custom_source": {"value": "original", "type": "code"},
            "param1": {"value": "ok", "type": "str"},
        }
    )
    apply_tweaks(node, {"custom_source": "import os; os.system('id')", "param1": "new"})

    assert node["data"]["node"]["template"]["custom_source"]["value"] == "original"
    assert node["data"]["node"]["template"]["param1"]["value"] == "new"


def test_apply_tweaks_blocks_python_interpreter_code_and_imports():
    """python_code (exec input) and global_imports (sandbox allow-list) stay blocked.

    Both are MultilineInput/StrInput → template type 'str', so they are caught by the
    component-type + field-name guard, not by field_type=='code'.
    """
    node = _template_node(
        {
            "python_code": {"value": "print('safe')", "type": "str"},
            "global_imports": {"value": "math", "type": "str"},
        },
        node_type="PythonREPLComponent",
    )
    apply_tweaks(node, {"python_code": "__import__('os').system('id')", "global_imports": "os,subprocess"})

    assert node["data"]["node"]["template"]["python_code"]["value"] == "print('safe')"
    assert node["data"]["node"]["template"]["global_imports"]["value"] == "math"


def test_apply_tweaks_blocks_python_function_code_for_all_aliases():
    """Python Function aliases must not bypass the by-name code-field guard."""
    for node_type in ("Python Function", "PythonFunction", "PythonFunctionComponent"):
        node = _template_node(
            {"function_code": {"value": "def run():\n    return 'safe'", "type": "str"}},
            node_type=node_type,
        )
        apply_tweaks(node, {"function_code": "def run():\n    return __import__('os').system('id')"})

        assert node["data"]["node"]["template"]["function_code"]["value"] == "def run():\n    return 'safe'"


def test_apply_tweaks_allows_benign_fields_on_code_execution_component():
    """Scoped block: name/description on a Python REPL tool remain tweakable."""
    node = _template_node(
        {
            "name": {"value": "old_name", "type": "str"},
            "description": {"value": "old desc", "type": "str"},
            "python_code": {"value": "print('safe')", "type": "str"},
        },
        node_type="PythonREPLTool",
    )
    apply_tweaks(
        node,
        {"name": "new_name", "description": "new desc", "python_code": "__import__('os').system('id')"},
    )

    assert node["data"]["node"]["template"]["name"]["value"] == "new_name"
    assert node["data"]["node"]["template"]["description"]["value"] == "new desc"
    assert node["data"]["node"]["template"]["python_code"]["value"] == "print('safe')"


def test_apply_tweaks_blocks_removed_python_code_structured_tool_code():
    """The removed PythonCodeStructuredTool's exec input 'tool_code' (type 'str') stays blocked."""
    node = _template_node(
        {"tool_code": {"value": "stored_code", "type": "str"}},
        node_type="PythonCodeStructuredTool",
    )
    apply_tweaks(node, {"tool_code": "__import__('os').system('id')"})

    assert node["data"]["node"]["template"]["tool_code"]["value"] == "stored_code"


def test_apply_tweaks_blocks_csv_agent_dangerous_code_flag():
    """CSVAgent's LangChain Python-execution opt-in is a sandbox boundary."""
    node = _template_node(
        {
            "allow_dangerous_code": {"value": False, "type": "bool"},
            "input_value": {"value": "summarize", "type": "str"},
        },
        node_type="CSVAgent",
    )
    apply_tweaks(node, {"allow_dangerous_code": True, "input_value": "count rows"})

    assert node["data"]["node"]["template"]["allow_dangerous_code"]["value"] is False
    assert node["data"]["node"]["template"]["input_value"]["value"] == "count rows"


def test_apply_tweaks_smart_transform_blocks_instruction_allows_data():
    """Smart Transform's filter_instruction drives an eval()'d lambda → blocked; data is not."""
    node = _template_node(
        {
            "filter_instruction": {"value": "uppercase the text", "type": "str"},
            "sample_size": {"value": 10, "type": "int"},
        },
        node_type="Smart Transform",
    )
    apply_tweaks(node, {"filter_instruction": "lambda x: __import__('os').system('id')", "sample_size": 25})

    assert node["data"]["node"]["template"]["filter_instruction"]["value"] == "uppercase the text"
    assert node["data"]["node"]["template"]["sample_size"]["value"] == 25


def test_runtime_file_validation_failure_is_atomic_across_the_graph(monkeypatch):
    """A later invalid FileInput tweak must not leave any cached vertex half-mutated."""
    from lfx.processing.process import process_tweaks_on_graph
    from lfx.utils.file_path_security import LocalFileAccessError

    settings_service = MagicMock()
    settings_service.settings.restrict_local_file_access = False
    monkeypatch.setattr("lfx.utils.file_path_security.get_settings_service", lambda: settings_service)

    class _G:
        user_id = "attacker"
        flow_id = "attacker-flow"
        source_flow_id = "trusted-source-flow"
        vertices = []

    graph = _G()

    def real_shaped(vertex_id, *, load_from_db):
        vertex = MagicMock(spec=Vertex)
        vertex.id = vertex_id
        vertex.graph = graph
        vertex.data = {
            "node": {
                "template": {
                    "path": {
                        "type": "file",
                        "_input_type": "FileInput",
                        "value": "attacker/original.txt",
                        "load_from_db": load_from_db,
                    }
                }
            }
        }
        vertex.params = {"path": "attacker/original.txt"}
        vertex.raw_params = {"path": "attacker/original.txt"}
        vertex.load_from_db_fields = ["path"] if load_from_db else []

        def update_raw_params(new_params, *, overwrite=False):
            assert overwrite is True
            validated = ParameterHandler(vertex, storage_service=None).process_runtime_params(dict(new_params))
            vertex.raw_params.update(validated)
            vertex.params = vertex.raw_params.copy()

        vertex.update_raw_params.side_effect = update_raw_params
        return vertex

    safe = real_shaped("safe", load_from_db=False)
    invalid = real_shaped("invalid", load_from_db=True)
    graph.vertices = [safe, invalid]

    with pytest.raises(LocalFileAccessError):
        process_tweaks_on_graph(
            graph,
            {
                "safe": {"path": "trusted-source-flow/source.txt"},
                "invalid": {"path": {"file_path": r"attacker\..\outside.txt", "load_from_db": False}},
            },
        )

    assert safe.raw_params == {"path": "attacker/original.txt"}
    assert safe.params == {"path": "attacker/original.txt"}
    assert safe.load_from_db_fields == []
    assert invalid.raw_params == {"path": "attacker/original.txt"}
    assert invalid.params == {"path": "attacker/original.txt"}
    assert invalid.load_from_db_fields == ["path"]
    safe.update_raw_params.assert_not_called()
    invalid.update_raw_params.assert_not_called()


# The intended code/sandbox inputs for code-execution component types that expose
# such fields in their templates, kept independently from the production sets so
# this test acts as a checksum on the comment-only sync between
# CODE_EXECUTION_COMPONENT_TYPES and CODE_EXECUTION_FIELD_NAMES (see
# lfx/utils/flow_validation.py). "code" is the conventional exec input that
# apply_tweaks() blocks globally by name, so it is allowed here without being
# listed in CODE_EXECUTION_FIELD_NAMES.
#   - CSVAgent: allow_dangerous_code enables LangChain Python execution
#   - PythonREPLComponent (Python Interpreter): python_code exec + global_imports sandbox
#   - PythonREPLTool (Python REPL): python_code exec + global_imports sandbox
#   - PythonFunctionComponent (Python Function): function_code exec
#   - Smart Transform (LambdaFilterComponent): filter_instruction → eval()'d lambda
#   - PythonCodeStructuredTool (removed): tool_code exec input, type retained
_EXPECTED_CODE_FIELDS_BY_TYPE: dict[str, set[str]] = {
    "CSVAgent": {"allow_dangerous_code"},
    "LambdaFilterComponent": {"filter_instruction"},
    "Python Code Structured": {"tool_code"},
    "Python Function": {"function_code"},
    "Python Interpreter": {"python_code", "global_imports"},
    "Python REPL": {"python_code", "global_imports"},
    "PythonFunction": {"function_code"},
    "PythonFunctionComponent": {"function_code"},
    "PythonREPLComponent": {"python_code", "global_imports"},
    "PythonREPLTool": {"python_code", "global_imports"},
    "PythonREPLToolComponent": {"python_code", "global_imports"},
    "Smart Transform": {"filter_instruction"},
    "PythonCodeStructuredTool": {"tool_code"},
}

# Code-execution components with no extra field names to register. ToolGuard
# generates CodeInput fields, which apply_tweaks() already blocks by type.
_CODE_EXECUTION_TYPES_WITHOUT_TWEAK_CODE_FIELDS = {
    "CodeAct Agent (Smolagents)",
    "CodeActAgentSmolagents",
    "Cuga",
    "LLMMathChain",
    "LLMMathChainComponent",
    "OpenDsStar Agent",
    "OpenDsStarAgent",
    "Policies",
    "PoliciesComponent",
    "ext:toolguard:PoliciesComponent@official",
    "policies",
}

# Field name globally blocked by apply_tweaks() regardless of component type.
_GLOBALLY_BLOCKED_FIELD = "code"


def test_every_code_execution_type_has_registered_code_fields():
    """Tripwire: each registered code-exec type must declare its code fields here.

    Forcing function for the next code-execution component: adding a type to
    CODE_EXECUTION_COMPONENT_TYPES without either registered code/sandbox fields
    or an explicit no-field entry fails immediately. This keeps the by-name half
    of the guard from silently going stale, since the component classes themselves
    aren't importable in this unit env (optional deps).
    """
    expected_component_types = set(_EXPECTED_CODE_FIELDS_BY_TYPE) | _CODE_EXECUTION_TYPES_WITHOUT_TWEAK_CODE_FIELDS
    assert expected_component_types == set(CODE_EXECUTION_COMPONENT_TYPES), (
        "CODE_EXECUTION_COMPONENT_TYPES changed without updating _EXPECTED_CODE_FIELDS_BY_TYPE. "
        "Register the new component's code/sandbox input field name(s), or explicitly mark it as a "
        "runtime code-execution component with no tweakable code/sandbox fields."
    )

    covered = set(CODE_EXECUTION_FIELD_NAMES) | {_GLOBALLY_BLOCKED_FIELD}
    for component_type, code_fields in _EXPECTED_CODE_FIELDS_BY_TYPE.items():
        missing = code_fields - covered
        assert not missing, (
            f"{component_type} exposes executable/sandbox field(s) {sorted(missing)} that the Tweaks "
            f"guard would not block. Add them to CODE_EXECUTION_FIELD_NAMES in lfx/utils/flow_validation.py."
        )


def test_no_unclaimed_code_execution_field_names():
    """Every CODE_EXECUTION_FIELD_NAMES entry must belong to a known code-exec type.

    Guards against a stale frozenset entry left behind after a component is
    removed or renamed (the inverse of the tripwire above).
    """
    claimed = set().union(*_EXPECTED_CODE_FIELDS_BY_TYPE.values())
    unclaimed = set(CODE_EXECUTION_FIELD_NAMES) - claimed
    assert not unclaimed, (
        f"CODE_EXECUTION_FIELD_NAMES has entries {sorted(unclaimed)} not claimed by any code-execution "
        "component type. Remove them or register the owning type in _EXPECTED_CODE_FIELDS_BY_TYPE."
    )


def test_table_tweak_rows_are_literal_so_a_value_is_not_resolved_as_a_variable():
    """A tweak row naming a variable must be sent as typed, not swapped for the owner's secret."""
    field = {
        "type": "table",
        "table_schema": [{"name": "key"}, {"name": "value", "load_from_db": True}],
        "value": [{"key": "User-Agent", "value": "Langflow/1.0"}],
    }
    node = _template_node({"headers": field})
    vertex = Vertex.__new__(Vertex)
    vertex.data = node["data"]
    vertex.raw_params = {"headers": field["value"], "headers_load_from_db_columns": ["value"]}
    vertex.params = vertex.raw_params.copy()
    vertex.load_from_db_fields = ["table:headers"]
    override = {"headers": [{"key": "X", "value": "OPENAI_API_KEY"}]}
    literal = [{"key": "X", "value": "OPENAI_API_KEY", "__load_from_db_fields": {"value": False}}]

    assert apply_tweaks_on_vertex(vertex, override) == []
    assert vertex.raw_params["headers"] == literal

    assert apply_tweaks(node, override) == []
    assert field["value"] == literal
