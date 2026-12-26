"""Tests for JSON schema utilities, including self-referential schema handling."""

from unittest.mock import patch

import pytest
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from lfx.io.schema import flatten_schema
from lfx.schema.json_schema import create_input_schema_from_json_schema
from pydantic import BaseModel, ValidationError


class TestCreateInputSchemaFromJsonSchema:
    """Tests for create_input_schema_from_json_schema."""

    def test_simple_flat_schema(self):
        """A simple flat schema should build successfully."""
        schema = {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "A name"},
                "count": {"type": "integer"},
            },
            "required": ["name"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model is not None
        instance = model(name="hello")
        assert instance.name == "hello"  # type: ignore[attr-defined]
        assert instance.count is None  # type: ignore[attr-defined]

    def test_schema_with_defs(self):
        """A schema with $defs and $ref should resolve correctly."""
        schema = {
            "type": "object",
            "$defs": {
                "Address": {
                    "type": "object",
                    "properties": {
                        "street": {"type": "string"},
                        "city": {"type": "string"},
                    },
                    "required": ["street"],
                }
            },
            "properties": {
                "address": {"$ref": "#/$defs/Address"},
            },
            "required": ["address"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model is not None

    def test_self_referential_schema_does_not_recurse(self):
        """A self-referential schema (tree node) must not cause infinite recursion."""
        schema = {
            "type": "object",
            "$defs": {
                "TreeNode": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "string"},
                        "children": {
                            "type": "array",
                            "items": {"$ref": "#/$defs/TreeNode"},
                        },
                    },
                    "required": ["value"],
                }
            },
            "properties": {
                "root": {"$ref": "#/$defs/TreeNode"},
            },
            "required": ["root"],
        }
        # Must not raise RecursionError or any other exception
        model = create_input_schema_from_json_schema(schema)
        assert model is not None

    def test_circular_ref_chain_does_not_loop(self):
        """A circular $ref chain (A → B → A) must not cause infinite recursion."""
        schema = {
            "type": "object",
            "$defs": {
                "A": {"$ref": "#/$defs/B"},
                "B": {"$ref": "#/$defs/A"},
            },
            "properties": {
                "field": {"$ref": "#/$defs/A"},
            },
        }
        # Must not raise RecursionError
        model = create_input_schema_from_json_schema(schema)
        assert model is not None

    def test_directly_self_referential_def(self):
        """A $def that directly references itself must not cause infinite recursion."""
        schema = {
            "type": "object",
            "$defs": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "integer"},
                        "next": {"$ref": "#/$defs/Node"},
                    },
                    "required": ["value"],
                }
            },
            "properties": {
                "head": {"$ref": "#/$defs/Node"},
            },
            "required": ["head"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model is not None

    def test_self_referential_fallback_type(self):
        """Self-referential field should fall back to dict, not disappear."""
        schema = {
            "type": "object",
            "$defs": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "integer"},
                        "next": {"$ref": "#/$defs/Node"},
                    },
                    "required": ["value"],
                }
            },
            "properties": {"head": {"$ref": "#/$defs/Node"}},
            "required": ["head"],
        }
        model = create_input_schema_from_json_schema(schema)
        # Verify the model can be instantiated with nested data
        instance = model(head={"value": 1, "next": {"value": 2}})
        assert instance.head is not None

    def test_self_referential_logs_warning(self):
        """Self-referential detection should emit a warning."""
        schema = {
            "type": "object",
            "$defs": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "string"},
                        "next": {"$ref": "#/$defs/Node"},
                    },
                }
            },
            "properties": {"head": {"$ref": "#/$defs/Node"}},
        }
        with patch("lfx.schema.json_schema.logger") as mock_logger:
            create_input_schema_from_json_schema(schema)
            # At least one warning about self-referential should be logged
            warning_calls = [str(c) for c in mock_logger.warning.call_args_list]
            assert any("Self-referential" in call or "self-referential" in call for call in warning_calls)

    def test_schema_with_defs_instantiation(self):
        """A schema with $defs should produce a model that can be instantiated."""
        schema = {
            "type": "object",
            "$defs": {
                "Address": {
                    "type": "object",
                    "properties": {
                        "street": {"type": "string"},
                        "city": {"type": "string"},
                    },
                    "required": ["street"],
                }
            },
            "properties": {
                "address": {"$ref": "#/$defs/Address"},
            },
            "required": ["address"],
        }
        model = create_input_schema_from_json_schema(schema)
        instance = model(address={"street": "123 Main St"})
        assert instance.address is not None

    def test_non_object_root_raises(self):
        """A root schema that is not type 'object' should raise ValueError."""
        schema = {"type": "array", "items": {"type": "string"}}
        with pytest.raises(ValueError, match="Root schema must be type 'object'"):
            create_input_schema_from_json_schema(schema)

    @staticmethod
    def _two_level_nested_ref_schema():
        return {
            "$defs": {
                "Inner": {
                    "type": "object",
                    "required": ["key"],
                    "properties": {
                        "key": {"type": "string"},
                        "count": {"type": "integer", "default": 0},
                    },
                },
                "Outer": {
                    "type": "object",
                    "required": ["name", "inner"],
                    "properties": {
                        "name": {"type": "string"},
                        "inner": {"$ref": "#/$defs/Inner"},
                    },
                },
            },
            "type": "object",
            "required": ["payload"],
            "properties": {"payload": {"$ref": "#/$defs/Outer"}},
        }

    def test_two_level_nested_refs_resolve_to_models_not_dict(self):
        """Two-level nested $defs/$ref must resolve to nested BaseModels, not dict.

        Regression: previously, parse_type stripped the $ref and named both nested
        models AnonModel0 (because len(model_cache) is 0 during recursive descent),
        falsely tripping the self-reference guard and collapsing Inner to dict.
        """
        schema = self._two_level_nested_ref_schema()
        model = create_input_schema_from_json_schema(schema)

        outer_type = model.model_fields["payload"].annotation
        # payload is required, so it stays a BaseModel (not Optional)
        assert isinstance(outer_type, type)
        assert issubclass(outer_type, BaseModel)
        inner_type = outer_type.model_fields["inner"].annotation
        assert inner_type is not dict, "inner should be a BaseModel, not dict"
        assert isinstance(inner_type, type)
        assert issubclass(inner_type, BaseModel)

        # A valid payload (with inner.key) must validate successfully.
        instance = model.model_validate({"payload": {"name": "test", "inner": {"key": "k"}}})
        assert instance.payload.name == "test"
        assert instance.payload.inner.key == "k"

    def test_two_level_nested_refs_missing_inner_field_raises(self):
        """Omitting the required `inner` field must raise ValidationError on payload.inner."""
        schema = self._two_level_nested_ref_schema()
        model = create_input_schema_from_json_schema(schema)
        with pytest.raises(ValidationError) as excinfo:
            model.model_validate({"payload": {"name": "test"}})
        # The error must reference payload.inner specifically.
        assert any(err["loc"][:2] == ("payload", "inner") for err in excinfo.value.errors())

    def test_two_level_nested_refs_no_self_referential_warning(self):
        """A non-self-referential two-level nested $ref schema must not log self-ref warnings."""
        schema = self._two_level_nested_ref_schema()
        with patch("lfx.schema.json_schema.logger") as mock_logger:
            create_input_schema_from_json_schema(schema)
            warning_calls = [str(c) for c in mock_logger.warning.call_args_list]
            assert not any("Self-referential" in c or "self-referential" in c for c in warning_calls), (
                f"Unexpected self-referential warning: {warning_calls}"
            )

    def test_sibling_inline_objects_get_distinct_models(self):
        """Two sibling inline-object properties must produce distinct nested models.

        Regression: anonymous model names previously used len(model_cache), which is
        not unique during recursive descent and caused inline siblings to collide.
        """
        schema = {
            "type": "object",
            "properties": {
                "first": {
                    "type": "object",
                    "properties": {"a": {"type": "string"}},
                    "required": ["a"],
                },
                "second": {
                    "type": "object",
                    "properties": {"b": {"type": "integer"}},
                    "required": ["b"],
                },
            },
            "required": ["first", "second"],
        }
        model = create_input_schema_from_json_schema(schema)
        first_type = model.model_fields["first"].annotation
        second_type = model.model_fields["second"].annotation
        assert isinstance(first_type, type)
        assert issubclass(first_type, BaseModel)
        assert isinstance(second_type, type)
        assert issubclass(second_type, BaseModel)
        assert first_type is not second_type
        assert "a" in first_type.model_fields
        assert "b" in second_type.model_fields

        instance = model.model_validate({"first": {"a": "x"}, "second": {"b": 1}})
        assert instance.first.a == "x"
        assert instance.second.b == 1

    @pytest.mark.parametrize(
        "tags_schema",
        [
            {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}], "default": None},
            {"type": ["array", "null"], "items": {"type": "string"}},
        ],
        ids=["anyOf-null", "type-list-null"],
    )
    def test_nullable_array_keeps_item_type(self, tags_schema):
        """A nullable array (list[str] | None) must keep its item type in the generated schema.

        Regression: the nullable shortcut mapped "array" to a bare ``list``, so the
        generated JSON schema had ``"items": {}``. Gemini rejects that for the whole
        request with ``items: missing field``.
        """
        schema = {"type": "object", "properties": {"tags": tags_schema}}
        model = create_input_schema_from_json_schema(schema)

        prop = model.model_json_schema()["properties"]["tags"]
        variants = prop.get("anyOf", [prop])
        arr = next(v for v in variants if v.get("type") == "array")
        assert arr["items"] == {"type": "string"}

        assert model.model_validate({"tags": ["a", "b"]}).tags == ["a", "b"]
        assert model.model_validate({}).tags is None

    @pytest.mark.parametrize(
        "tags_schema",
        [
            {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]},
            {"type": ["array", "null"], "items": {"type": "string"}},
        ],
        ids=["anyOf-null", "type-list-null"],
    )
    def test_required_nullable_array_accepts_null_but_not_omission(self, tags_schema):
        """A required nullable array keeps its item type, accepts an explicit null and rejects omission."""
        schema = {"type": "object", "properties": {"tags": tags_schema}, "required": ["tags"]}
        model = create_input_schema_from_json_schema(schema)

        assert model.model_validate({"tags": None}).tags is None
        assert model.model_validate({"tags": ["a"]}).tags == ["a"]
        with pytest.raises(ValidationError):
            model.model_validate({})
        with pytest.raises(ValidationError):
            model.model_validate({"tags": [1]})

    @pytest.mark.parametrize(
        "items_schema",
        [
            {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]},
            {"$ref": "#/$defs/Row"},
        ],
        ids=["inline-object", "ref"],
    )
    def test_nullable_array_of_objects_keeps_item_model(self, items_schema):
        """Item models of a nullable array are built, not collapsed to a bare ``list`` of untyped values."""
        schema = {
            "type": "object",
            "properties": {"rows": {"anyOf": [{"type": "array", "items": items_schema}, {"type": "null"}]}},
            "$defs": {"Row": {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}},
        }
        model = create_input_schema_from_json_schema(schema)

        assert model.model_validate({"rows": [{"a": 1}]}).rows[0].a == 1
        with pytest.raises(ValidationError):
            model.model_validate({"rows": [{"a": "not-an-int"}]})

    def test_nullable_array_item_type_survives_tool_schema_conversion(self):
        """The tool schema handed to the model provider must carry ``items`` for a nullable array param."""
        schema = {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "tags": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}], "default": None},
            },
            "required": ["query"],
        }
        tool = StructuredTool.from_function(
            func=lambda **_: "",
            name="search",
            description="Search.",
            args_schema=create_input_schema_from_json_schema(schema),
        )

        tags = convert_to_openai_tool(tool)["function"]["parameters"]["properties"]["tags"]
        arr = next(v for v in tags.get("anyOf", [tags]) if v.get("type") == "array")
        assert arr["items"] == {"type": "string"}


class TestMapValueSchemas:
    def test_typed_map_validates_values_and_exports_their_type(self):
        class SearchArgs(BaseModel):
            counts: dict[str, int]

        model = create_input_schema_from_json_schema(SearchArgs.model_json_schema())
        assert model.model_validate({"counts": {"docs": 3}}).counts == {"docs": 3}
        with pytest.raises(ValidationError) as exc:
            model.model_validate({"counts": {"docs": "not-an-integer"}})
        assert exc.value.errors()[0]["loc"] == ("counts", "docs")

        tool = StructuredTool.from_function(
            func=lambda **_: "", name="search", description="Search.", args_schema=model
        )
        counts = convert_to_openai_tool(tool)["function"]["parameters"]["properties"]["counts"]
        assert counts["additionalProperties"] == {"type": "integer"}

    def test_map_of_arrays_validates_referenced_items(self):
        schema = {
            "type": "object",
            "properties": {
                "groups": {
                    "type": "object",
                    "additionalProperties": {"type": "array", "items": {"$ref": "#/$defs/Row"}},
                }
            },
            "$defs": {"Row": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
        }
        model = create_input_schema_from_json_schema(schema)
        data = {"groups": {"one": [{"id": 1}]}}
        assert model.model_validate(data).model_dump() == data
        with pytest.raises(ValidationError) as exc:
            model.model_validate({"groups": {"one": [{}]}})
        assert exc.value.errors()[0]["loc"] == ("groups", "one", 0, "id")

    @pytest.mark.parametrize(
        ("value_schema", "values"),
        [
            ({"anyOf": [{"type": "string"}, {"type": "integer"}]}, {"a": "text", "b": 3}),
            ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, {"a": 3, "b": None}),
            ({"type": ["string", "integer", "null"]}, {"a": "text", "b": 3, "c": None}),
        ],
        ids=["heterogeneous", "nullable", "type-array"],
    )
    def test_map_values_preserve_union_members(self, value_schema, values):
        schema = {"type": "object", "properties": {"data": {"type": "object", "additionalProperties": value_schema}}}
        model = create_input_schema_from_json_schema(schema)
        assert model.model_validate({"data": values}).model_dump() == {"data": values}
        with pytest.raises(ValidationError):
            model.model_validate({"data": {"a": []}})

    @pytest.mark.parametrize("with_union", [False, True], ids=["array", "union"])
    def test_recursive_array_map_values(self, with_union):
        ref = {"$ref": "#/$defs/Nested"}
        array = {"type": "array", "items": ref}
        schema = {
            "type": "object",
            "properties": {"data": {"type": "object", "additionalProperties": ref}},
            "$defs": {"Nested": {"anyOf": [{"type": "integer"}, array]} if with_union else array},
        }
        model = create_input_schema_from_json_schema(schema)
        data = {"data": {"empty": [], "nested": [[]]}}
        assert model.model_validate(data).model_dump() == data
        with pytest.raises(ValidationError):
            model.model_validate({"data": {"invalid": {}}})

    @pytest.mark.parametrize("additional", [True, {}])
    def test_free_form_map_keeps_arbitrary_values(self, additional):
        schema = {"type": "object", "properties": {"data": {"type": "object", "additionalProperties": additional}}}
        model = create_input_schema_from_json_schema(schema)
        data = {"data": {"count": 1, "rows": [{"id": "a"}]}}
        assert model.model_validate(data).model_dump() == data

    def test_recursive_map_stops_at_a_free_form_dict(self):
        schema = {
            "type": "object",
            "properties": {"tree": {"$ref": "#/$defs/Tree"}},
            "$defs": {"Tree": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Tree"}}},
        }
        model = create_input_schema_from_json_schema(schema)
        data = {"tree": {"branch": {"leaf": {}}}}
        assert model.model_validate(data).model_dump() == data


class TestUnderscorePropertyNames:
    """JSON Schema allows names such as Glean's ``_user_goal``; Pydantic reserves leading underscores."""

    @pytest.mark.parametrize("nested", [False, True])
    @pytest.mark.parametrize(("snake_name", "camel_key"), [("_foo_bar", "_fooBar"), ("foo_bar", "fooBar")])
    def test_camel_alias_cannot_supply_a_different_wire_property(self, nested, snake_name, camel_key):
        schema = {
            "type": "object",
            "properties": {snake_name: {"type": "string"}, "_fooBar": {"type": "string"}},
            "required": [snake_name, "_fooBar"],
        }
        values = {camel_key: "only the camel-named property"}
        if nested:
            schema = {"type": "object", "properties": {"opts": schema}}
            values = {"opts": values}

        model = create_input_schema_from_json_schema(schema)

        with pytest.raises(ValidationError) as exc_info:
            model.model_validate(values)

        assert exc_info.value.errors()[0]["type"] == "missing"
        assert exc_info.value.errors()[0]["loc"] == (("opts", "foo_bar") if nested else ("foo_bar",))

        payload = values["opts"] if nested else values
        payload[snake_name] = "the snake-named property"
        expected = {snake_name: "the snake-named property", "_fooBar": "only the camel-named property"}
        assert model.model_validate(values).model_dump(by_alias=True) == ({"opts": expected} if nested else expected)

    def test_underscore_property_builds_and_accepts_field_or_wire_name(self):
        schema = {
            "type": "object",
            "properties": {"query": {"type": "string"}, "_user_goal": {"type": "string"}},
            "required": ["query", "_user_goal"],
        }

        model = create_input_schema_from_json_schema(schema)

        assert list(model.model_fields) == ["query", "user_goal"]
        assert model.model_validate({"query": "q", "user_goal": "g"}).user_goal == "g"
        assert model.model_validate({"query": "q", "_user_goal": "g"}).user_goal == "g"

    def test_underscore_property_dumps_under_its_wire_name(self):
        schema = {
            "type": "object",
            "properties": {
                "_user_goal": {"type": "string"},
                "opts": {"type": "object", "properties": {"_trace_id": {"type": "string"}}},
            },
        }
        model = create_input_schema_from_json_schema(schema)

        dumped = model.model_validate({"user_goal": "g", "opts": {"trace_id": "t"}}).model_dump(by_alias=True)

        assert dumped == {"_user_goal": "g", "opts": {"_trace_id": "t"}}

    def test_sanitized_name_next_to_its_unprefixed_sibling_keeps_both_values(self):
        schema = {
            "type": "object",
            "properties": {"_foo": {"type": "string"}, "foo": {"type": "string"}},
            "required": ["_foo", "foo"],
        }
        model = create_input_schema_from_json_schema(schema)

        by_field = model.model_validate({"foo_1": "private", "foo": "public"})
        by_wire = model.model_validate({"_foo": "private", "foo": "public"})

        assert list(model.model_fields) == ["foo_1", "foo"]
        assert list(model.model_json_schema()["properties"]) == ["foo_1", "foo"]
        assert by_field.model_dump(by_alias=True) == {"_foo": "private", "foo": "public"}
        assert by_wire.model_dump(by_alias=True) == {"_foo": "private", "foo": "public"}


class TestFlattenSchema:
    """Tests for flatten_schema self-referential handling."""

    def test_flat_schema_passthrough(self):
        """An already-flat schema should be returned unchanged."""
        schema = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "age": {"type": "integer"},
            },
            "required": ["name"],
        }
        result = flatten_schema(schema)
        assert result is schema  # Fast path: returns the same object

    def test_self_referential_schema_does_not_recurse(self):
        """A self-referential schema must not cause infinite recursion in _walk."""
        schema = {
            "type": "object",
            "$defs": {
                "TreeNode": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "string"},
                        "children": {
                            "type": "array",
                            "items": {"$ref": "#/$defs/TreeNode"},
                        },
                    },
                }
            },
            "properties": {
                "root": {"$ref": "#/$defs/TreeNode"},
            },
        }
        # Must not raise RecursionError
        result = flatten_schema(schema)
        assert result is not None
        assert "properties" in result
        # The non-recursive leaf "root.value" should be present
        assert "root.value" in result["properties"]

    def test_circular_ref_in_flatten_does_not_loop(self):
        """A circular $ref chain must not loop in _resolve_if_ref."""
        schema = {
            "type": "object",
            "$defs": {
                "A": {"$ref": "#/$defs/B"},
                "B": {"$ref": "#/$defs/A"},
            },
            "properties": {
                "field": {"$ref": "#/$defs/A"},
            },
        }
        # Must not raise RecursionError or loop infinitely
        result = flatten_schema(schema)
        assert result is not None

    def test_flatten_self_ref_preserves_non_recursive_fields(self):
        """Non-recursive fields of a self-referential schema should still appear."""
        schema = {
            "type": "object",
            "$defs": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "string"},
                        "next": {"$ref": "#/$defs/Node"},
                    },
                }
            },
            "properties": {"head": {"$ref": "#/$defs/Node"}},
        }
        result = flatten_schema(schema)
        # The non-recursive leaf "head.value" must NOT be lost
        assert "head.value" in result["properties"]

    def test_flatten_self_ref_logs_warning(self):
        """Self-referential detection in flatten_schema should emit a warning."""
        schema = {
            "type": "object",
            "$defs": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "string"},
                        "next": {"$ref": "#/$defs/Node"},
                    },
                }
            },
            "properties": {"head": {"$ref": "#/$defs/Node"}},
        }
        with patch("lfx.io.schema.logger") as mock_logger:
            flatten_schema(schema)
            warning_calls = [str(c) for c in mock_logger.warning.call_args_list]
            assert any("circular" in call.lower() or "self-referential" in call.lower() for call in warning_calls)

    def test_flatten_missing_def_logs_warning(self):
        """A $ref pointing to a nonexistent $def should log a warning."""
        schema = {
            "type": "object",
            "$defs": {},
            "properties": {
                "field": {"$ref": "#/$defs/NonExistent"},
            },
        }
        with patch("lfx.io.schema.logger") as mock_logger:
            flatten_schema(schema)
            warning_calls = [str(c) for c in mock_logger.warning.call_args_list]
            assert any("not found" in call.lower() for call in warning_calls)
