"""JSON Schema utilities for LFX."""

from typing import Any, Literal, get_args, get_origin

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, create_model

from lfx.log.logger import logger

NULLABLE_TYPE_LENGTH = 2  # Number of types in a nullable union (the type itself + null)


def _matches_json_type(value: Any, json_type: str) -> bool:
    """Return True if a Python value matches the given JSON Schema primitive type."""
    if json_type == "null":
        return value is None
    if json_type == "boolean":
        return isinstance(value, bool)
    if json_type == "integer":
        # JSON Schema treats integral floats such as 2.0 as integers.
        if isinstance(value, float):
            return value.is_integer()
        return isinstance(value, int) and not isinstance(value, bool)
    if json_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if json_type == "string":
        return isinstance(value, str)
    if json_type == "array":
        return isinstance(value, list)
    if json_type == "object":
        return isinstance(value, dict)
    return True


def _filter_enum_by_type(values: list[Any], type_constraint: Any) -> list[Any]:
    """Filter enum values against a JSON Schema ``type`` constraint (str or list[str])."""
    if isinstance(type_constraint, str):
        allowed_types = [type_constraint]
    elif isinstance(type_constraint, list):
        allowed_types = [x for x in type_constraint if isinstance(x, str)]
        if not allowed_types:
            return values
    else:
        return values
    return [v for v in values if any(_matches_json_type(v, jt) for jt in allowed_types)]


def _enum_to_literal(values: Any, type_constraint: Any = None) -> Any:
    """Convert a JSON Schema enum list to ``typing.Literal`` if all values are supported.

    When ``type_constraint`` is provided, values that do not match the declared
    JSON Schema type(s) are filtered out. Falls back to ``None`` for empty lists
    or values that ``typing.Literal`` does not accept (such as dicts, lists, or
    floats).
    """
    if not isinstance(values, list) or not values:
        return None
    if type_constraint is not None:
        values = _filter_enum_by_type(values, type_constraint)
        if not values:
            return None
    if any(v is not None and not isinstance(v, (str, int, bool)) for v in values):
        return None
    return Literal[tuple(values)]  # ty: ignore[invalid-type-form]


def _intersect_enum_lists(first: list[Any], second: list[Any]) -> list[Any]:
    """Intersect two JSON Schema enum lists, preserving Python type distinction (bool != int)."""
    return [v for v in first if any(v == w and type(v) is type(w) for w in second)]


def _merge_literals(literals: list[Any]) -> Any:
    """Merge several ``Literal`` annotations into one ``Literal`` holding every value.

    A single ``Literal`` validates exactly like a union of literals, but downstream
    consumers (such as the Langflow form adapter) only understand the single form.
    """
    values: list[Any] = []
    for literal in literals:
        for value in get_args(literal):
            if not any(value == existing and type(value) is type(existing) for existing in values):
                values.append(value)
    return Literal[tuple(values)]  # ty: ignore[invalid-type-form]


def _split_optional_literal(annotation: Any) -> tuple[Any, bool] | None:
    """Split ``Literal[...]`` or ``Literal[...] | None`` into ``(literal, accepts_none)``; ``None`` otherwise."""
    if get_origin(annotation) is Literal:
        return annotation, False
    args = get_args(annotation)
    if type(None) in args:
        rest = [arg for arg in args if arg is not type(None)]
        if len(rest) == 1 and get_origin(rest[0]) is Literal:
            return rest[0], True
    return None


def _snake_to_camel(name: str) -> str:
    """Convert snake_case to camelCase, preserving leading/trailing underscores."""
    if not name:
        return name

    # Handle leading underscores
    leading = ""
    start_idx = 0
    while start_idx < len(name) and name[start_idx] == "_":
        leading += "_"
        start_idx += 1

    # Handle trailing underscores
    trailing = ""
    end_idx = len(name)
    while end_idx > start_idx and name[end_idx - 1] == "_":
        trailing += "_"
        end_idx -= 1

    # Convert the middle part
    middle = name[start_idx:end_idx]
    if not middle:
        return name  # All underscores

    components = middle.split("_")
    camel = components[0] + "".join(word.capitalize() for word in components[1:])

    return leading + camel + trailing


def _safe_field_name(name: str, used: set[str], reserved: set[str] | None = None) -> str:
    """Return a Pydantic-safe field name for a JSON Schema property name.

    Pydantic reserves leading-underscore names for private attributes, so a
    property such as Glean's ``_user_goal`` (a legal JSON Schema name) makes
    ``create_model`` raise ``NameError``. Strip the leading underscores and
    de-duplicate deterministically; the original wire name is kept reachable
    through ``validation_alias``.

    ``reserved`` lists every wire property name of this object. When stripping
    the leading underscore would collide with another property's wire name
    (``_foo`` sanitized to ``foo`` while ``foo`` is also a real property), the
    candidate is shifted so the sanitized field name cannot capture input
    intended for the other property.
    """
    base = name.lstrip("_") or "field"
    candidate = base
    i = 1
    while candidate in used or (reserved is not None and candidate in reserved and candidate != name):
        candidate = f"{base}_{i}"
        i += 1
    used.add(candidate)
    return candidate


def _alias_choices(safe_name: str, wire_name: str, reserved_names: set[str]) -> AliasChoices:
    """Build validation aliases: safe field name first, then wire and camelCase.

    The safe name must stay first: it is the name the UI and the LLM-facing JSON
    schema use. It can never shadow a sibling property, because
    ``_safe_field_name`` already skips any candidate that is another property's
    wire name (``_foo`` next to ``foo`` becomes ``foo_1``).
    A camelCase alias is included only when it cannot shadow a sibling's wire
    name or sanitized field name.
    """
    aliases = [safe_name]
    if safe_name != wire_name:
        aliases.append(wire_name)
    if "_" in wire_name:
        camel_case_name = _snake_to_camel(wire_name)
        if camel_case_name not in reserved_names and camel_case_name not in aliases:
            aliases.append(camel_case_name)
    return AliasChoices(*aliases)


def create_input_schema_from_json_schema(schema: dict[str, Any]) -> type[BaseModel]:
    """Dynamically build a Pydantic model from a JSON schema (with $defs).

    Non-required fields become Optional[...] with default=None.
    """
    if schema.get("type") != "object":
        msg = "Root schema must be type 'object'"
        raise ValueError(msg)

    defs: dict[str, dict[str, Any]] = schema.get("$defs", {})
    model_cache: dict[str, type[BaseModel]] = {}
    # Tracks $def names currently being built to detect self-referential schemas
    building: set[str] = set()
    # Monotonic counter for anonymous nested-object models. Using len(model_cache)
    # is unsafe during recursive descent because the cache is populated only after
    # a build completes, causing concurrent in-progress models to collide on the
    # same name and falsely trigger the self-reference guard.
    anon_counter: list[int] = [0]

    def _next_anon_name() -> str:
        n = anon_counter[0]
        anon_counter[0] += 1
        return f"AnonModel{n}"

    def resolve_ref(s: dict[str, Any] | None) -> dict[str, Any]:
        """Follow a $ref chain until you land on a real subschema."""
        if s is None:
            return {}
        visited: set[str] = set()
        while "$ref" in s:
            ref_name = s["$ref"].split("/")[-1]
            if ref_name in visited:
                logger.warning("Parsing input schema: Circular $ref detected for '%s', treating as string", ref_name)
                return {"type": "string"}
            visited.add(ref_name)
            s = defs.get(ref_name)
            if s is None:
                logger.warning("Parsing input schema: Definition '%s' not found", ref_name)
                return {"type": "string"}
        return s

    def parse_type(s: dict[str, Any] | None) -> Any:
        """Map a JSON Schema subschema to a Python type (possibly nested)."""
        if s is None:
            return None
        # Preserve the original subschema so we can detect when an object was
        # reached via a named $ref and route it through _build_model's $ref branch
        # for stable naming and cache reuse.
        original = s
        sibling_enum = original.get("enum") if isinstance(original, dict) and "$ref" in original else None
        s = resolve_ref(s)

        if "anyOf" in s:
            any_of = s["anyOf"]
            any_of_enum = s.get("enum") if isinstance(s.get("enum"), list) else None
            if isinstance(sibling_enum, list):
                any_of_enum = (
                    _intersect_enum_lists(any_of_enum, sibling_enum) if any_of_enum is not None else sibling_enum
                )

            if any_of_enum is not None:
                allowed: list[Any] = []
                for sub in any_of:
                    if not isinstance(sub, dict):
                        continue
                    resolved_sub = resolve_ref(sub)
                    branch_vals = _filter_enum_by_type(any_of_enum, resolved_sub.get("type"))
                    if isinstance(resolved_sub.get("enum"), list):
                        branch_vals = _intersect_enum_lists(branch_vals, resolved_sub["enum"])
                    for v in branch_vals:
                        if not any(v == existing and type(v) is type(existing) for existing in allowed):
                            allowed.append(v)
                # The property's own "type" (next to anyOf) still applies, e.g. "string" excludes null.
                lit = _enum_to_literal(allowed, s.get("type"))
                if lit is not None:
                    return lit

            # Handle nullable enum (e.g. {"anyOf": [{"type": "string", "enum": [...]}, {"type": "null"}]})
            dict_subs = [sub for sub in any_of if isinstance(sub, dict)]
            if len(dict_subs) == NULLABLE_TYPE_LENGTH and any(sub.get("type") == "null" for sub in dict_subs):
                non_null_sub = next((sub for sub in dict_subs if sub.get("type") != "null"), None)
                if non_null_sub is not None:
                    resolved_non_null = resolve_ref(non_null_sub)
                    if "enum" in resolved_non_null:
                        lit = _enum_to_literal(resolved_non_null["enum"], resolved_non_null.get("type"))
                        if lit is not None:
                            # The sibling {"type": "null"} branch always admits None.
                            return lit | None

            # Handle common pattern for nullable types (anyOf with string and null)
            subtypes = [sub.get("type") for sub in any_of if isinstance(sub, dict) and "type" in sub]

            # Check if this is a simple nullable type (e.g., str | None)
            if len(subtypes) == NULLABLE_TYPE_LENGTH and "null" in subtypes:
                # Get the non-null type
                non_null_type = next(t for t in subtypes if t != "null")
                # Keep the item type for nullable arrays (e.g. list[str] | None);
                # a bare `list` produces `items: {}`, which Gemini rejects.
                if non_null_type == "array":
                    arr = next(sub for sub in any_of if isinstance(sub, dict) and sub.get("type") == "array")
                    return list[parse_type(arr.get("items", {}))] | None
                # Map it to Python type
                if isinstance(non_null_type, str):
                    return {
                        "string": str,
                        "integer": int,
                        "number": float,
                        "boolean": bool,
                        "object": dict,
                        "array": list,
                    }.get(non_null_type, Any)
                return Any

            # For other anyOf cases, merge the branches into one Literal only when every
            # non-null branch is an enum (e.g. anyOf: [{enum: ["a"]}, {enum: ["b"]}]);
            # otherwise preserve the existing behavior of returning the first non-null type.
            has_null = any(isinstance(sub, dict) and sub.get("type") == "null" for sub in any_of)
            parsed_branches = [(sub, parse_type(sub)) for sub in any_of]
            non_null = [(sub, t) for sub, t in parsed_branches if t is not None and t is not type(None)]
            # {"type": "null"} branches parse to Any; they are covered by has_null, not by the merge.
            value_branches = [
                (sub, t) for sub, t in non_null if not (isinstance(sub, dict) and sub.get("type") == "null")
            ]
            # Nested nullable enum branches (Literal[...] | None) merge too; their None carries over.
            split_branches = [split for _, t in value_branches if (split := _split_optional_literal(t)) is not None]
            if value_branches and len(split_branches) == len(value_branches):
                merged = _merge_literals([literal for literal, _ in split_branches])
                return merged | None if has_null or any(nullable for _, nullable in split_branches) else merged
            if non_null:
                first_sub, first_type = non_null[0]
                if get_origin(first_type) is Literal and isinstance(first_sub, dict):
                    # Another branch admits values outside this enum, so keep the branch's
                    # base type (as before enums were supported) instead of the narrower Literal.
                    resolved_first = resolve_ref(first_sub)
                    return parse_type({k: v for k, v in resolved_first.items() if k != "enum"})
                return first_type
            return str

        effective_enum = s.get("enum")
        if isinstance(sibling_enum, list):
            effective_enum = (
                _intersect_enum_lists(effective_enum, sibling_enum)
                if isinstance(effective_enum, list)
                else sibling_enum
            )
        if effective_enum is not None:
            lit = _enum_to_literal(effective_enum, s.get("type"))
            if lit is not None:
                return lit

        t = s.get("type", "any")  # Use string "any" as default instead of Any type
        if isinstance(t, list):
            # JSON Schema: "type": ["string", "null"] for nullable
            non_null = [x for x in t if x != "null" and isinstance(x, str)]
            if non_null:
                if non_null[0] == "array":
                    # Same as above for the "type": ["array", "null"] form
                    item_type: Any = parse_type(s.get("items", {}))
                    return list[item_type] | None if "null" in t else list[item_type]
                prim = {
                    "string": str,
                    "integer": int,
                    "number": float,
                    "boolean": bool,
                    "object": dict,
                    "array": list,
                }.get(non_null[0], Any)
                return prim | None if "null" in t else prim
            return Any
        if t == "array":
            item_schema = s.get("items", {})
            schema_type: Any = parse_type(item_schema)
            return list[schema_type]

        if t == "object":
            # Generic object (no properties) ⇒ dict[str, Any] for free-form key-value pairs
            # This preserves nested dictionaries (fixes issue #9881)
            if not s.get("properties"):
                return dict[str, Any]
            # If the object was reached via a named $ref, pass the original $ref-bearing
            # subschema so _build_model uses its $ref branch (stable name, cache reuse).
            if isinstance(original, dict) and "$ref" in original:
                return _build_model(_next_anon_name(), original)
            # Inline object with defined properties ⇒ anonymous nested model
            return _build_model(_next_anon_name(), s)

        # primitive fallback
        return {
            "string": str,
            "integer": int,
            "number": float,
            "boolean": bool,
            "object": dict,
            "array": list,
        }.get(t, Any)

    def _build_model(name: str, subschema: dict[str, Any]) -> type[BaseModel]:
        """Create (or fetch) a BaseModel subclass for the given object schema."""
        # If this came via a named $ref, use that name. The recursive _build_model
        # call below handles `building` tracking and cache population itself, so we
        # must NOT pre-add `refname` to `building` here — doing so would cause the
        # recursive call to falsely see itself as self-referential and fall back to
        # dict on the very first visit of a non-recursive def.
        if "$ref" in subschema:
            refname = subschema["$ref"].split("/")[-1]
            if refname in model_cache:
                return model_cache[refname]
            # Already in progress (true self-reference encountered via $ref)
            if refname in building:
                logger.warning("Parsing input schema: Self-referential $ref '%s' detected, treating as dict", refname)
                return dict  # type: ignore[return-value]
            target = defs.get(refname)
            if not target:
                msg = f"Definition '{refname}' not found"
                raise ValueError(msg)
            return _build_model(refname, target)

        # Named anonymous or inline: avoid clashes by name
        if name in model_cache:
            return model_cache[name]
        # Self-referential: this model name is already being built — fall back to dict
        if name in building:
            logger.warning("Parsing input schema: Self-referential model '%s' detected, treating as dict", name)
            return dict  # type: ignore[return-value]

        building.add(name)
        try:
            props = subschema.get("properties", {})
            reqs = {r for r in (subschema.get("required") or []) if isinstance(r, str)}
            fields: dict[str, Any] = {}

            used_names: set[str] = set()
            wire_names = set(props)
            safe_names = {prop: _safe_field_name(prop, used_names, wire_names) for prop in props}
            reserved_names = wire_names | used_names
            for prop_name, prop_schema in props.items():
                safe_name = safe_names[prop_name]
                py_type = parse_type(prop_schema)
                is_required = prop_name in reqs
                if not is_required:
                    py_type = py_type | None
                    default = prop_schema.get("default", None)
                else:
                    default = ...  # required by Pydantic

                # Add alias for camelCase if field name is snake_case
                field_kwargs = {"description": prop_schema.get("description")}
                if "_" in prop_name:
                    field_kwargs["validation_alias"] = _alias_choices(safe_name, prop_name, reserved_names)
                    # Emit the original wire name (including leading underscores)
                    # on model_dump(by_alias=True), not the sanitized field name.
                    field_kwargs["serialization_alias"] = prop_name

                fields[safe_name] = (py_type, Field(default, **field_kwargs))

            # Preserve extras unless schema sets additionalProperties:false (#9881, #10975).
            extra_mode = "ignore" if subschema.get("additionalProperties") is False else "allow"
            model_cls = create_model(name, __config__=ConfigDict(extra=extra_mode), **fields)
        finally:
            building.discard(name)
        model_cache[name] = model_cls
        return model_cls

    # build the top - level "InputSchema" from the root properties
    top_props = schema.get("properties", {})
    top_reqs = {r for r in (schema.get("required") or []) if isinstance(r, str)}
    top_fields: dict[str, Any] = {}

    top_used_names: set[str] = set()
    top_wire_names = set(top_props)
    top_safe_names = {prop: _safe_field_name(prop, top_used_names, top_wire_names) for prop in top_props}
    top_reserved_names = top_wire_names | top_used_names
    for fname, fdef in top_props.items():
        safe_name = top_safe_names[fname]
        py_type = parse_type(fdef)
        if fname not in top_reqs:
            py_type = py_type | None
            default = fdef.get("default", None)
        else:
            default = ...

        # Add alias for camelCase if field name is snake_case
        field_kwargs = {"description": fdef.get("description")}
        if "_" in fname:
            field_kwargs["validation_alias"] = _alias_choices(safe_name, fname, top_reserved_names)
            field_kwargs["serialization_alias"] = fname

        top_fields[safe_name] = (py_type, Field(default, **field_kwargs))

    # Same JSON Schema rule applies at the root: preserve extras unless explicitly forbidden.
    top_extra_mode = "ignore" if schema.get("additionalProperties") is False else "allow"
    return create_model("InputSchema", __config__=ConfigDict(extra=top_extra_mode), **top_fields)
