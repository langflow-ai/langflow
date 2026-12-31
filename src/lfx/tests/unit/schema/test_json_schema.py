"""Tests for JSON schema utilities, including self-referential schema handling."""

from typing import Literal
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

    def test_nested_enum_preserved_and_validated(self):
        """Nested array-of-object enum constraints must survive conversion and validate values (issue #17296)."""
        schema = {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "intent": {
                                "type": "string",
                                "enum": ["classification", "concept_definition"],
                            }
                        },
                        "required": ["intent"],
                    },
                }
            },
            "required": ["tasks"],
        }
        model = create_input_schema_from_json_schema(schema)
        json_schema = model.model_json_schema()

        intent_schema = json_schema["$defs"]["AnonModel0"]["properties"]["intent"]
        assert intent_schema["enum"] == ["classification", "concept_definition"]
        assert intent_schema["type"] == "string"

        valid = model.model_validate({"tasks": [{"intent": "classification"}]})
        assert valid.tasks[0].intent == "classification"

        with pytest.raises(ValidationError):
            model.model_validate({"tasks": [{"intent": "classify"}]})

    def test_top_level_enum_preserved_and_validated(self):
        """A top-level enum property must preserve its allowed values and reject others."""
        schema = {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["fast", "accurate"]},
                "retries": {"type": "integer", "enum": [1, 2, 3]},
                "label": {"enum": ["alpha", "beta"]},
            },
            "required": ["mode"],
        }
        model = create_input_schema_from_json_schema(schema)
        props = model.model_json_schema()["properties"]

        assert props["mode"]["enum"] == ["fast", "accurate"]
        label_variants = props["label"].get("anyOf", [props["label"]])
        assert any(v.get("enum") == ["alpha", "beta"] for v in label_variants)
        retries_variants = props["retries"].get("anyOf", [props["retries"]])
        assert any(v.get("enum") == [1, 2, 3] for v in retries_variants)

        instance = model.model_validate({"mode": "fast", "retries": 2, "label": "alpha"})
        assert instance.mode == "fast"
        assert instance.retries == 2
        assert instance.label == "alpha"

        with pytest.raises(ValidationError):
            model.model_validate({"mode": "slow"})
        with pytest.raises(ValidationError):
            model.model_validate({"mode": "fast", "retries": 4})

    @pytest.mark.parametrize(
        "status_schema",
        [
            {"anyOf": [{"type": "string", "enum": ["open", "closed"]}, {"type": "null"}]},
            {"anyOf": [{"enum": ["open", "closed"]}, {"type": "null"}]},
            {"type": ["string", "null"], "enum": ["open", "closed", None]},
        ],
        ids=["anyOf-typed-null", "anyOf-untyped-null", "type-list-null-in-enum"],
    )
    def test_nullable_enum_accepts_none_and_validates(self, status_schema):
        """A required nullable enum must accept None and allowed values, and reject others."""
        schema = {
            "type": "object",
            "properties": {"status": status_schema},
            "required": ["status"],
        }
        model = create_input_schema_from_json_schema(schema)
        prop = model.model_json_schema()["properties"]["status"]
        variants = prop.get("anyOf", [prop])
        assert any(v.get("enum") and "open" in v["enum"] and "closed" in v["enum"] for v in variants)

        assert model.model_validate({"status": None}).status is None
        assert model.model_validate({"status": "open"}).status == "open"
        with pytest.raises(ValidationError):
            model.model_validate({"status": "invalid"})

    def test_type_list_null_with_enum_excluding_null_rejects_none(self):
        """When type allows null but enum excludes null, both constraints apply and None must fail."""
        schema = {
            "type": "object",
            "properties": {"status": {"type": ["string", "null"], "enum": ["open", "closed"]}},
            "required": ["status"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_validate({"status": "open"}).status == "open"
        with pytest.raises(ValidationError):
            model.model_validate({"status": None})
        with pytest.raises(ValidationError):
            model.model_validate({"status": "invalid"})

    def test_anyof_multiple_enum_branches_preserved(self):
        """Multiple enum branches in anyOf must all remain valid instead of keeping only the first."""
        schema = {
            "type": "object",
            "properties": {
                "choice": {
                    "anyOf": [
                        {"type": "string", "enum": ["a"]},
                        {"type": "string", "enum": ["b"]},
                    ]
                }
            },
            "required": ["choice"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_validate({"choice": "a"}).choice == "a"
        assert model.model_validate({"choice": "b"}).choice == "b"
        with pytest.raises(ValidationError):
            model.model_validate({"choice": "c"})

    def test_anyof_non_literal_branches_keep_first_non_null_type(self):
        """Non-Literal anyOf branches must keep the existing behavior of returning the first non-null type."""
        schema = {
            "type": "object",
            "properties": {
                "value": {
                    "anyOf": [
                        {"type": "string"},
                        {"type": "integer"},
                    ]
                }
            },
            "required": ["value"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_fields["value"].annotation is str

    def test_anyof_enum_branches_merge_into_one_literal(self):
        """Enum-only anyOf branches become a single Literal, which form adapters can turn into one dropdown."""
        schema = {
            "type": "object",
            "properties": {
                "choice": {"anyOf": [{"type": "string", "enum": ["a"]}, {"type": "string", "enum": ["b", "a"]}]},
                "maybe": {"anyOf": [{"enum": ["x"]}, {"enum": ["y"]}, {"type": "null"}]},
            },
            "required": ["choice", "maybe"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_fields["choice"].annotation == Literal["a", "b"]
        assert model.model_json_schema()["properties"]["choice"]["enum"] == ["a", "b"]
        assert model.model_validate({"choice": "b", "maybe": None}).maybe is None
        assert model.model_validate({"choice": "a", "maybe": "y"}).maybe == "y"
        with pytest.raises(ValidationError):
            model.model_validate({"choice": "a", "maybe": "z"})

    def test_anyof_enum_with_unrestricted_branch_keeps_base_type(self):
        """An enum branch next to an unrestricted branch must not reject values the other branch allows."""
        schema = {
            "type": "object",
            "properties": {
                "value": {"anyOf": [{"type": "string", "enum": ["a", "b"]}, {"type": "string"}]},
            },
            "required": ["value"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_fields["value"].annotation is str
        assert model.model_validate({"value": "anything"}).value == "anything"

    def test_anyof_merges_nested_nullable_enum_branch(self):
        """A nested Literal[...] | None branch merges with sibling enum branches and keeps its null."""
        schema = {
            "type": "object",
            "properties": {
                "value": {
                    "anyOf": [
                        {"anyOf": [{"type": "string", "enum": ["a"]}, {"type": "null"}]},
                        {"type": "string", "enum": ["b"]},
                    ]
                }
            },
            "required": ["value"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_validate({"value": "a"}).value == "a"
        assert model.model_validate({"value": "b"}).value == "b"
        assert model.model_validate({"value": None}).value is None
        with pytest.raises(ValidationError):
            model.model_validate({"value": "c"})

    def test_anyof_enum_respects_outer_type(self):
        """The property's own type next to anyOf still applies: "string" excludes a null enum value."""
        schema = {
            "type": "object",
            "properties": {
                "strict": {"type": "string", "enum": ["a", None], "anyOf": [{"type": "string"}, {"type": "null"}]},
                "nullable": {
                    "type": ["string", "null"],
                    "enum": ["a", None],
                    "anyOf": [{"type": "string"}, {"type": "null"}],
                },
            },
            "required": ["strict", "nullable"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_validate({"strict": "a", "nullable": None}).nullable is None
        with pytest.raises(ValidationError):
            model.model_validate({"strict": None, "nullable": "a"})

    def test_integer_enum_keeps_integral_float(self):
        """JSON Schema treats 2.0 as an integer, so it must not be filtered out of an integer enum."""
        schema = {
            "type": "object",
            "properties": {"n": {"type": "integer", "enum": [1, 2.0]}},
            "required": ["n"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_validate({"n": 1}).n == 1
        assert model.model_validate({"n": 2}).n == 2

    def test_anyof_null_branch_admits_none_when_enum_type_excludes_null(self):
        """A separate {"type": "null"} branch admits None even when the enum branch's type filters it out."""
        schema = {
            "type": "object",
            "properties": {"value": {"anyOf": [{"type": "string", "enum": ["a", None]}, {"type": "null"}]}},
            "required": ["value"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_validate({"value": None}).value is None
        assert model.model_validate({"value": "a"}).value == "a"
        with pytest.raises(ValidationError):
            model.model_validate({"value": "b"})

    def test_enum_intersected_with_declared_type(self):
        """Enum values that conflict with the declared JSON Schema type must be excluded."""
        schema = {
            "type": "object",
            "properties": {
                "name": {"type": "string", "enum": ["a", None]},
                "code": {"type": "integer", "enum": [1, "a"]},
                "mixed": {"enum": ["a", 1, None]},
            },
            "required": ["name", "code", "mixed"],
        }
        model = create_input_schema_from_json_schema(schema)
        assert model.model_validate({"name": "a", "code": 1, "mixed": None}).mixed is None
        assert model.model_validate({"name": "a", "code": 1, "mixed": "a"}).mixed == "a"
        assert model.model_validate({"name": "a", "code": 1, "mixed": 1}).mixed == 1
        with pytest.raises(ValidationError):
            model.model_validate({"name": None, "code": 1, "mixed": "a"})
        with pytest.raises(ValidationError):
            model.model_validate({"name": "a", "code": "a", "mixed": "a"})

    def test_sibling_enum_with_ref_and_anyof(self):
        """Sibling enum constraints alongside $ref or anyOf must be preserved and intersected."""
        schema = {
            "type": "object",
            "$defs": {
                "PlainStr": {"type": "string"},
                "EnumStr": {"type": "string", "enum": ["a", "b"]},
            },
            "properties": {
                "narrowed_plain": {"$ref": "#/$defs/PlainStr", "enum": ["a"]},
                "narrowed_enum": {"$ref": "#/$defs/EnumStr", "enum": ["b", "c"]},
                "anyof_enum": {"anyOf": [{"type": "string"}, {"type": "null"}], "enum": ["a"]},
            },
            "required": ["narrowed_plain", "narrowed_enum", "anyof_enum"],
        }
        model = create_input_schema_from_json_schema(schema)
        valid = model.model_validate({"narrowed_plain": "a", "narrowed_enum": "b", "anyof_enum": "a"})
        assert valid.narrowed_plain == "a"
        assert valid.narrowed_enum == "b"
        assert valid.anyof_enum == "a"

        with pytest.raises(ValidationError):
            model.model_validate({"narrowed_plain": "b", "narrowed_enum": "b", "anyof_enum": "a"})
        with pytest.raises(ValidationError):
            model.model_validate({"narrowed_plain": "a", "narrowed_enum": "a", "anyof_enum": "a"})
        with pytest.raises(ValidationError):
            model.model_validate({"narrowed_plain": "a", "narrowed_enum": "c", "anyof_enum": "a"})
        with pytest.raises(ValidationError):
            model.model_validate({"narrowed_plain": "a", "narrowed_enum": "b", "anyof_enum": None})
        with pytest.raises(ValidationError):
            model.model_validate({"narrowed_plain": "a", "narrowed_enum": "b", "anyof_enum": "b"})

    def test_array_items_enum_and_ref_enum(self):
        """Enums in array items and $defs/$ref targets (including nullable) must be preserved."""
        schema = {
            "type": "object",
            "$defs": {
                "Color": {"type": "string", "enum": ["red", "green"]},
            },
            "properties": {
                "tags": {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}},
                "color": {"anyOf": [{"$ref": "#/$defs/Color"}, {"type": "null"}]},
            },
            "required": ["tags", "color"],
        }
        model = create_input_schema_from_json_schema(schema)
        props = model.model_json_schema()["properties"]
        assert props["tags"]["items"]["enum"] == ["a", "b"]

        instance = model.model_validate({"tags": ["a"], "color": "red"})
        assert instance.tags == ["a"]
        assert instance.color == "red"
        assert model.model_validate({"tags": ["b"], "color": None}).color is None

        with pytest.raises(ValidationError):
            model.model_validate({"tags": ["c"], "color": "red"})
        with pytest.raises(ValidationError):
            model.model_validate({"tags": ["a"], "color": "blue"})

    def test_non_hashable_and_unsupported_enum_values_fallback(self):
        """Enums with dicts, lists, floats, or empty lists fall back without failing."""
        schema = {
            "type": "object",
            "properties": {
                "obj": {"type": "object", "enum": [{"a": 1}, {"b": 2}]},
                "arr": {"type": "array", "items": {"type": "string"}, "enum": [["x"], ["y"]]},
                "ratio": {"type": "number", "enum": [0.5, 1.0]},
                "empty": {"type": "string", "enum": []},
            },
        }
        model = create_input_schema_from_json_schema(schema)
        instance = model.model_validate({"obj": {"c": 3}, "arr": ["z"], "ratio": 0.75, "empty": "anything"})
        assert instance.obj == {"c": 3}
        assert instance.arr == ["z"]
        assert instance.ratio == 0.75
        assert instance.empty == "anything"

    def test_schema_without_enum_unchanged(self):
        """A schema without enum keywords continues to produce unrestricted types."""
        schema = {
            "type": "object",
            "properties": {
                "intent": {"type": "string"},
                "count": {"type": "integer"},
            },
            "required": ["intent"],
        }
        model = create_input_schema_from_json_schema(schema)
        intent_prop = model.model_json_schema()["properties"]["intent"]
        assert intent_prop["type"] == "string"
        assert "enum" not in intent_prop
        assert model.model_validate({"intent": "anything"}).intent == "anything"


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
