"""MCP tool calls must reach the server under the server's own property names.

Pydantic cannot declare a field named ``_user_goal``, so the input model sanitizes it to
``user_goal``. The call must still send ``_user_goal``, or the server never receives it.
"""

from unittest.mock import AsyncMock

import pytest
from lfx.base.mcp.util import create_tool_coroutine, create_tool_func, update_tools
from lfx.schema.json_schema import create_input_schema_from_json_schema
from mcp.types import CallToolResult, Tool
from pydantic import ValidationError

SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "_user_goal": {"type": "string"},
        "opts": {"type": "object", "properties": {"_trace_id": {"type": "string"}, "page_size": {"type": "integer"}}},
    },
    "required": ["query", "_user_goal"],
}
FIELD_ARGS = {"query": "q", "user_goal": "g", "opts": {"trace_id": "t", "page_size": 5}}
WIRE_ARGS = {"query": "q", "_user_goal": "g", "opts": {"_trace_id": "t", "page_size": 5}}


class _RecordingClient:
    def __init__(self):
        self.calls: list[dict] = []

    async def run_tool(self, tool_name, arguments):  # noqa: ARG002
        self.calls.append(arguments)


@pytest.mark.parametrize("arguments", [FIELD_ARGS, WIRE_ARGS])
@pytest.mark.parametrize("allow_extras", [True, False])
async def test_tool_coroutine_sends_wire_property_names(arguments, allow_extras):
    client = _RecordingClient()
    schema = create_input_schema_from_json_schema({**SCHEMA, "additionalProperties": allow_extras})
    tool = create_tool_coroutine("search", schema, client)

    await tool(**arguments)

    assert client.calls == [WIRE_ARGS]


@pytest.mark.parametrize("arguments", [FIELD_ARGS, WIRE_ARGS])
@pytest.mark.parametrize("allow_extras", [True, False])
def test_tool_func_sends_wire_property_names(arguments, allow_extras):
    client = _RecordingClient()
    schema = create_input_schema_from_json_schema({**SCHEMA, "additionalProperties": allow_extras})
    tool = create_tool_func("search", schema, client)

    tool(**arguments)

    assert client.calls == [WIRE_ARGS]


@pytest.mark.parametrize("use_async", [True, False])
@pytest.mark.parametrize("alias", ["item_count", "_item_count", "_itemCount"])
async def test_tool_converts_wire_alias_values_before_validation(use_async, alias):
    schema = create_input_schema_from_json_schema(
        {
            "type": "object",
            "properties": {"_item_count": {"type": "integer"}},
            "required": ["_item_count"],
            "additionalProperties": False,
        }
    )
    client = _RecordingClient()
    factory = create_tool_coroutine if use_async else create_tool_func
    tool = factory("search", schema, client)

    if use_async:
        await tool(**{alias: "3"})
    else:
        tool(**{alias: "3"})

    assert client.calls == [{"_item_count": 3}]


@pytest.mark.parametrize("use_async", [True, False])
@pytest.mark.parametrize("wire_first", [True, False])
async def test_tool_prefers_field_value_without_leaking_duplicate_wire_alias(use_async, wire_first):
    schema = create_input_schema_from_json_schema(SCHEMA)
    arguments = {"_user_goal": "alternate", "user_goal": "preferred", "query": "q"}
    if not wire_first:
        arguments = dict(reversed(arguments.items()))
    client = _RecordingClient()
    factory = create_tool_coroutine if use_async else create_tool_func
    tool = factory("search", schema, client)

    if use_async:
        await tool(**arguments)
    else:
        tool(**arguments)

    assert client.calls == [{"query": "q", "_user_goal": "preferred"}]


@pytest.mark.parametrize("use_async", [True, False])
async def test_tool_keeps_colliding_properties_distinct(use_async):
    schema = create_input_schema_from_json_schema(
        {
            "type": "object",
            "properties": {"_foo": {"type": "string"}, "foo": {"type": "string"}},
            "required": ["_foo", "foo"],
        }
    )
    client = _RecordingClient()
    factory = create_tool_coroutine if use_async else create_tool_func
    tool = factory("search", schema, client)

    if use_async:
        await tool(_foo="private", foo="public")
    else:
        tool(_foo="private", foo="public")

    assert client.calls == [{"_foo": "private", "foo": "public"}]


async def _order_tool(schema):
    client = AsyncMock(_connected=True)
    client.connect_to_server.return_value = [Tool(name="orders", inputSchema=schema)]
    client.run_tool.return_value = CallToolResult(content=[])
    _, [tool], _ = await update_tools("shop", {"command": "uvx", "args": ["mcp-server-fetch"]}, mcp_stdio_client=client)
    return tool, client


async def _assert_order_arguments(schema, arguments, expected):
    tool, client = await _order_tool(schema)
    await tool.ainvoke(arguments)

    client.run_tool.assert_awaited_once_with("orders", arguments=expected)


@pytest.mark.parametrize("trace_key", ["trace.user_id", "_trace.user_id", "_trace.userId"])
async def test_declared_tool_keys_take_precedence_over_flattened_paths(trace_key):
    schema = {
        "type": "object",
        "properties": {
            "_trace.user_id": {"type": "string"},
            "sku_id[0]": {"type": "string"},
            "_labels": {"type": "array", "items": {"type": "string"}},
            "_options": {"type": "object", "properties": {"limit": {"type": "integer"}}},
        },
        "required": ["_trace.user_id", "sku_id[0]", "_labels", "_options"],
    }
    await _assert_order_arguments(
        schema,
        {trace_key: "T135", "sku_id[0]": "A01", "skuId[0]": "B02", "_options.limit": 3, "_labels[0]": "a"},
        {"_trace.user_id": "T135", "sku_id[0]": "A01", "_options": {"limit": 3}, "_labels": ["a"]},
    )


@pytest.mark.parametrize("container", ["object", ["object", "null"]])
async def test_flattened_paths_use_the_longest_declared_container(container):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "customer.options": {"type": "object"},
            "customer.options.page": {"type": "object", "properties": {"limit": {"type": "integer"}}},
            "_customer.tag_ids": {"type": "array", "items": {"type": "string"}},
            "line[0]": {"type": container},
        },
    }
    await _assert_order_arguments(
        schema,
        {"customer.options.page.limit": 3, "_customer.tagIds[0]": "VIP", "line[0].sku": "A01"},
        {"customer.options.page": {"limit": 3}, "_customer.tag_ids": ["VIP"], "line[0]": {"sku": "A01"}},
    )


@pytest.mark.parametrize(("field_type", "explicit"), [("string", {}), ("object", {"line[0]": {"id": "marker"}})])
async def test_indexed_path_skips_scalar_or_already_supplied_parents(field_type, explicit):
    schema = {
        "type": "object",
        "properties": {
            "line": {"type": "array", "items": {"type": "object"}},
            "line[0]": {"type": field_type},
        },
    }
    await _assert_order_arguments(schema, {**explicit, "line[0].sku": "A01"}, {**explicit, "line": [{"sku": "A01"}]})


async def test_flattened_paths_only_use_parents_that_accept_the_child():
    row = {"type": "object", "properties": {"sku": {"type": "string"}}, "required": ["sku"]}
    marker = {"type": "object", "properties": {"label": {"type": "string"}}, "additionalProperties": False}
    schema = {"type": "object", "properties": {"line": {"type": "array", "items": row}, "line[0]": marker}}

    await _assert_order_arguments(
        schema,
        {"line[0].label": "first", "line[0].sku": "A", "line[1].sku": "B"},
        {"line[0]": {"label": "first"}, "line": [{"sku": "A"}, {"sku": "B"}]},
    )


@pytest.mark.parametrize("reverse", [False, True])
async def test_flattened_children_fill_supplied_rows_without_changing_the_input(reverse):
    text = {"type": "string"}
    row = {"type": "object", "properties": {"name": text, "sku.id": text}, "additionalProperties": False}
    marker = {"type": "object", "properties": {"label": text}, "additionalProperties": False}
    schema = {"type": "object", "properties": {"line": {"type": "array", "items": row}, "line[0]": marker}}
    rows = [{"name": "tea"}]
    arguments = {"line": rows, "line[0].name": "alternate", "line[0].sku.id": "A", "line[0].label": "first"}
    if reverse:
        arguments = dict(reversed(arguments.items()))

    await _assert_order_arguments(
        schema, arguments, {"line": [{"name": "tea", "sku.id": "A"}], "line[0]": {"label": "first"}}
    )
    assert rows == [{"name": "tea"}]


async def test_untyped_array_can_receive_a_child_rejected_by_a_literal_field():
    marker = {"type": "object", "properties": {"label": {"type": "string"}}, "additionalProperties": False}
    schema = {"type": "object", "properties": {"line": {}, "line[0]": marker}, "additionalProperties": False}

    await _assert_order_arguments(schema, {"line[0].sku": "A"}, {"line": [{"sku": "A"}]})


async def test_indexed_aliases_fill_the_same_list_and_prefer_the_field_name():
    schema = {"type": "object", "properties": {"_tag_ids": {"type": "array", "items": {"type": "string"}}}}
    arguments = {"tag_ids[0]": "first", "_tag_ids[1]": "second", "_tagIds[0]": "alternate"}

    await _assert_order_arguments(schema, arguments, {"_tag_ids": ["first", "second"]})


async def test_invalid_child_under_a_supplied_literal_parent_is_validated_before_dispatch():
    marker = {"type": "object", "properties": {"sku": {"type": "string"}}}
    schema = {"type": "object", "properties": {"line[0]": marker}, "additionalProperties": False}
    tool, client = await _order_tool(schema)

    with pytest.raises(ValidationError) as exc:
        await tool.ainvoke({"line[0]": {}, "line[0].sku.id": "A"})

    assert exc.value.errors()[0]["type"] == "string_type"
    client.run_tool.assert_not_called()


@pytest.mark.parametrize("reverse", [False, True])
async def test_flattened_paths_do_not_descend_into_scalar_fields(reverse):
    text = {"type": "string"}
    row = {"type": "object", "properties": {"sku": {"type": "object"}, "tags": {"type": "array", "items": text}}}
    marker = {"type": "object", "properties": {"sku": text, "tags": text}}
    schema = {"type": "object", "properties": {"line": {"type": "array", "items": row}, "line[0]": marker}}
    arguments = {"line[0].sku": "SKU", "line[0].sku.id": "A", "line[0].tags": "Tags", "line[0].tags[0]": "sale"}

    await _assert_order_arguments(
        schema,
        dict(reversed(arguments.items())) if reverse else arguments,
        {"line[0]": {"sku": "SKU", "tags": "Tags"}, "line": [{"sku": {"id": "A"}, "tags": ["sale"]}]},
    )
