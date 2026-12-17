"""Metadata-driven secret-scrubbing helpers for serialized flow data.

This module is deliberately independent of the API and service layers so flow
payloads can be scrubbed at any export boundary without importing FastAPI.
The scrubber removes values identified by field metadata, secret-shaped names,
and credential-bearing URL structure. It cannot prove that an arbitrary value
stored in an otherwise ordinary field is not a secret.
"""

from __future__ import annotations

import re
from collections import Counter
from copy import deepcopy
from json import JSONDecodeError, loads
from shlex import split
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4, uuid5

from lfx.base.models.model_metadata import get_provider_param_mapping
from lfx.base.models.provider_registry import provider_id_for, provider_name_for_id
from lfx.utils.secrets import is_credential_header_name, is_secret_name

from langflow.utils import mcp_config_secrets as _mcp_config_secrets

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

API_WORDS = ["api", "key", "token"]

_ASCII_CONTROL_CUTOFF = 0x20
_ASCII_DELETE = 0x7F
_VARIABLE_REFERENCE_MAX_LENGTH = 256

# Per-row override of a table column's ``load_from_db`` flag, written by the
# table cell editor and read by ``lfx.interface.initialize.loading``. Duplicated
# rather than imported to keep this module free of runtime dependencies.
_TABLE_LOAD_FROM_DB_FIELDS = "__load_from_db_fields"
_HIDDEN_VALUE_METADATA_KEYS = frozenset(
    {"id", "key", "name", "header", "password", "load_from_db", "type", "_input_type", _TABLE_LOAD_FROM_DB_FIELDS}
)
_MODEL_KEY_POINTER = "api_key_param"
_CANVAS_LAYOUT_KEYS = frozenset(
    {
        "position",
        "positionAbsolute",
        "width",
        "height",
        "selected",
        "dragging",
        "measured",
        "sourcePosition",
        "targetPosition",
        "style",
    }
)

# Defense-in-depth for several widely used credential formats, not an exhaustive
# provider catalog. ``load_from_db`` is the required reference marker, while
# this additional check rejects a matching free-form variable name rather than
# risk packaging a raw credential from inconsistent metadata.
_CREDENTIAL_VALUE_PATTERN = re.compile(
    r"""^(?:
        sk-[A-Za-z0-9_-]{8,}
        | (?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{8,}
        | github_pat_[A-Za-z0-9_]{8,}
        | glpat-[A-Za-z0-9_-]{8,}
        | hf_[A-Za-z0-9]{8,}
        | xox[abps]-[A-Za-z0-9-]{8,}
        | (?:AKIA|ASIA)[0-9A-Z]{16}
    )$""",
    re.VERBOSE,
)


class HiddenFieldMetadataError(ValueError):
    """A shared graph changed metadata used to hide an owner's value."""


class UnresolvedVariableBindingError(ValueError):
    """A deployment field references a variable the project owner does not have."""


class UncarriedCredentialError(UnresolvedVariableBindingError):
    """Packaging would empty a credential that nothing declares, so the deploy would run without it.

    A subclass so every caller that already refuses an unresolved binding refuses this too.
    """


def has_api_terms(word: str) -> bool:
    """Return whether a field name identifies an API credential."""
    return "api" in word and ("key" in word or ("token" in word and "tokens" not in word))


def remove_api_keys(flow: dict) -> dict:
    """Null legacy password-marked API key fields in a serialized flow."""
    flow_data = flow.get("data")
    if not isinstance(flow_data, dict):
        return flow

    nodes = flow_data.get("nodes")
    if not isinstance(nodes, list):
        return flow

    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_data = node.get("data")
        if not isinstance(node_data, dict):
            continue
        node_inner = node_data.get("node")
        if not isinstance(node_inner, dict):
            continue
        template = node_inner.get("template")
        if not isinstance(template, dict):
            continue
        for value in template.values():
            if not isinstance(value, dict):
                continue
            name = value.get("name")
            if isinstance(name, str) and has_api_terms(name) and value.get("password"):
                value["value"] = None

    return flow


def strip_secret_field_values(flow_data: dict | None) -> dict | None:
    """Return a deep-copied flow-data mapping with persisted secrets removed."""
    # Only ``None`` short-circuits. An empty mapping must still be copied: callers promise
    # the returned data is detached from the ORM-backed payload, and returning the
    # original ``{}`` would alias it.
    if flow_data is None:
        return flow_data
    return strip_secret_field_values_in_place(deepcopy(flow_data))


def restore_redacted_flow_values(incoming_data: dict, stored_data: dict | None) -> dict:
    """Restore hidden values in a shared editor's detached graph for save or run.

    A non-owner receives a scrubbed flow and may send that graph back for an
    edit. Restore only null values that the read scrubber hid
    in the same stored node and template field. The metadata that classified
    a hidden value must still match the stored field. A non-null edit remains
    the editor's own value. If an owner's value is restored, the executable
    graph must remain unchanged: other inputs can redirect or return the key.
    """
    restored = deepcopy(incoming_data)
    if not isinstance(stored_data, dict):
        return restored
    redacted_data = strip_secret_field_values(stored_data)
    if not isinstance(redacted_data, dict):
        return restored

    restored_hidden_value_anywhere = False
    node_frames = [(restored.get("nodes"), stored_data.get("nodes"), redacted_data.get("nodes"))]
    while node_frames:
        incoming_nodes, stored_nodes, redacted_nodes = node_frames.pop()
        if not all(isinstance(nodes, list) for nodes in (incoming_nodes, stored_nodes, redacted_nodes)):
            continue
        incoming_ids = Counter(
            node.get("id") for node in incoming_nodes if isinstance(node, dict) and isinstance(node.get("id"), str)
        )
        stored_ids = Counter(
            node.get("id") for node in stored_nodes if isinstance(node, dict) and isinstance(node.get("id"), str)
        )
        redacted_stored_ids = {
            stored_node.get("id")
            for stored_node, redacted_node in zip(stored_nodes, redacted_nodes, strict=False)
            if isinstance(stored_node, dict)
            and isinstance(redacted_node, dict)
            and stored_node != redacted_node
            and isinstance(stored_node.get("id"), str)
        }
        stored_by_id = {
            node["id"]: node
            for node in stored_nodes
            if isinstance(node, dict) and isinstance(node.get("id"), str) and stored_ids[node["id"]] == 1
        }
        redacted_by_id = {
            node["id"]: node for node in redacted_nodes if isinstance(node, dict) and isinstance(node.get("id"), str)
        }
        for incoming_node in incoming_nodes:
            if not isinstance(incoming_node, dict):
                continue
            node_id = incoming_node.get("id")
            if not isinstance(node_id, str):
                continue
            if incoming_ids[node_id] != 1 or stored_ids[node_id] > 1:
                if node_id in redacted_stored_ids:
                    raise HiddenFieldMetadataError
                continue
            stored_node = stored_by_id.get(node_id)
            redacted_node = redacted_by_id.get(node_id)
            if stored_node is None or redacted_node is None:
                continue
            if stored_node != redacted_node and incoming_node.get("type") != stored_node.get("type"):
                raise HiddenFieldMetadataError
            incoming_inner = _node_inner(incoming_node)
            stored_inner = _node_inner(stored_node)
            redacted_inner = _node_inner(redacted_node)
            if not all(isinstance(inner, dict) for inner in (incoming_inner, stored_inner, redacted_inner)):
                if stored_node != redacted_node:
                    raise HiddenFieldMetadataError
                continue
            if stored_inner != redacted_inner and incoming_inner.get("type") != stored_inner.get("type"):
                raise HiddenFieldMetadataError
            incoming_template = incoming_inner.get("template")
            stored_template = stored_inner.get("template")
            redacted_template = redacted_inner.get("template")
            if stored_template != redacted_template and not isinstance(incoming_template, dict):
                raise HiddenFieldMetadataError
            if all(isinstance(template, dict) for template in (incoming_template, stored_template, redacted_template)):
                restored_hidden_value = False
                for field_name in stored_template.keys() - incoming_template.keys():
                    if stored_template[field_name] != redacted_template.get(field_name):
                        raise HiddenFieldMetadataError
                for field_name, incoming_field in incoming_template.items():
                    stored_field = stored_template.get(field_name)
                    redacted_field = redacted_template.get(field_name)
                    if not all(isinstance(field, dict) for field in (incoming_field, stored_field, redacted_field)):
                        continue
                    if "value" in incoming_field and "value" in stored_field and "value" in redacted_field:
                        if _frontend_cleared_hidden_binding(incoming_field, stored_field, redacted_field):
                            # A shared canvas receives a null variable name, then its
                            # missing-variable hook may clear the binding to "".
                            # Preserve the owner's binding for a layout-only save.
                            incoming_template[field_name] = deepcopy(stored_field)
                            restored_hidden_value = True
                            continue
                        before_restore = deepcopy(incoming_field["value"])
                        restored_value = _restore_redacted_value(
                            incoming_field["value"], stored_field["value"], redacted_field["value"]
                        )
                        if restored_value != before_restore and {
                            key: value for key, value in incoming_field.items() if key != "value"
                        } != {key: value for key, value in stored_field.items() if key != "value"}:
                            raise HiddenFieldMetadataError
                        restored_hidden_value |= restored_value != before_restore
                        incoming_field["value"] = restored_value
                restored_hidden_value_anywhere |= restored_hidden_value

            incoming_flow = incoming_inner.get("flow")
            stored_flow = stored_inner.get("flow")
            redacted_flow = redacted_inner.get("flow")
            if stored_flow != redacted_flow and not isinstance(incoming_flow, dict):
                raise HiddenFieldMetadataError
            if all(isinstance(flow, dict) for flow in (incoming_flow, stored_flow, redacted_flow)):
                incoming_nested = incoming_flow.get("data")
                stored_nested = stored_flow.get("data")
                redacted_nested = redacted_flow.get("data")
                if stored_nested != redacted_nested and not isinstance(incoming_nested, dict):
                    raise HiddenFieldMetadataError
                if all(isinstance(data, dict) for data in (incoming_nested, stored_nested, redacted_nested)):
                    node_frames.append(
                        (incoming_nested.get("nodes"), stored_nested.get("nodes"), redacted_nested.get("nodes"))
                    )
    if restored_hidden_value_anywhere:
        _ensure_shared_graph_execution_unchanged(restored, stored_data)
    return restored


def restore_request_variable_references(
    source: object,
    sanitized: object,
    request_variables: Mapping[str, object],
) -> None:
    """Restore scrubbed variable names in place only when the current request supplies them.

    The read scrubber nulls secret-looking values, including the variable *name* in a
    ``load_from_db`` field or table cell. That name is not the stored secret, and a
    shared or public run needs it to resolve a request-scoped override. Restore only
    references that have a matching request value so the run cannot fall back to an
    owner's database variables or ambient environment credentials.
    """
    if isinstance(source, dict) and isinstance(sanitized, dict):
        source_value = source.get("value")
        if source.get("load_from_db") is True and isinstance(source_value, str) and source_value in request_variables:
            sanitized["value"] = source_value

        row_load_from_db_fields = source.get(_TABLE_LOAD_FROM_DB_FIELDS)
        if isinstance(row_load_from_db_fields, dict):
            variable_fields = [name for name, enabled in row_load_from_db_fields.items() if enabled is True]
        elif isinstance(row_load_from_db_fields, list):
            variable_fields = row_load_from_db_fields
        else:
            variable_fields = []
        for field_name in variable_fields:
            variable_name = source.get(field_name)
            if isinstance(field_name, str) and isinstance(variable_name, str) and variable_name in request_variables:
                sanitized[field_name] = variable_name

        if source.get("_input_type") == "ToolCatalogInput":
            _restore_catalog_request_references(source.get("value"), sanitized.get("value"), request_variables)

        for key, source_child in source.items():
            if key in sanitized:
                restore_request_variable_references(source_child, sanitized[key], request_variables)
    elif isinstance(source, list) and isinstance(sanitized, list):
        for source_item, sanitized_item in zip(source, sanitized, strict=False):
            restore_request_variable_references(source_item, sanitized_item, request_variables)


def _node_inner(node: dict) -> dict | None:
    node_data = node.get("data")
    inner = node_data.get("node") if isinstance(node_data, dict) else None
    return inner if isinstance(inner, dict) else None


def _frontend_cleared_hidden_binding(incoming: dict, stored: dict, redacted: dict) -> bool:
    """Recognize the UI's empty-value cleanup of a hidden variable reference."""
    return (
        stored.get("load_from_db") is True
        and incoming.get("load_from_db") is False
        and stored.get("value") != redacted.get("value")
        and redacted.get("value") is None
        and incoming.get("value") == ""
        and {key: value for key, value in incoming.items() if key not in {"value", "load_from_db"}}
        == {key: value for key, value in stored.items() if key not in {"value", "load_from_db"}}
    )


def _restore_redacted_value(incoming: object, stored: object, redacted: object) -> object:
    """Copy just the leaves removed by the read scrubber into an incoming value."""
    if incoming is None:
        return deepcopy(stored) if redacted is None else None
    if isinstance(incoming, dict) and isinstance(stored, dict) and isinstance(redacted, dict):
        if stored != redacted:
            for key in (stored.keys() & redacted.keys()) - incoming.keys():
                if stored[key] != redacted[key]:
                    raise HiddenFieldMetadataError
        before_restore = deepcopy(incoming)
        for key in (incoming.keys() & redacted.keys()) - stored.keys():
            # The scrubber added this null (a tool-catalog setting left at its secret default); drop it unchanged.
            if incoming[key] is None and redacted[key] is None:
                del incoming[key]
        for key in incoming.keys() & stored.keys() & redacted.keys():
            incoming[key] = _restore_redacted_value(incoming[key], stored[key], redacted[key])
        if stored != redacted and incoming != before_restore:
            metadata_keys = _HIDDEN_VALUE_METADATA_KEYS & (stored.keys() | incoming.keys())
            for key in metadata_keys:
                if key not in incoming or key not in stored or incoming[key] != stored[key]:
                    raise HiddenFieldMetadataError
    elif isinstance(incoming, list) and isinstance(stored, list) and isinstance(redacted, list):
        stored_keys = Counter(_structured_row_identity(item) for item in stored)
        incoming_keys = Counter(_structured_row_identity(item) for item in incoming)
        stored_by_key = {
            key: index
            for index, item in enumerate(stored)
            if (key := _structured_row_identity(item)) is not None and stored_keys[key] == 1
        }
        for index, incoming_item in enumerate(incoming):
            key = _structured_row_identity(incoming_item)
            if key is not None:
                # Reordered rows can keep their own values; duplicate row
                # identifiers must never inherit a different row's credential.
                if incoming_keys[key] != 1 or key not in stored_by_key:
                    if any(
                        _structured_row_identity(stored_item) == key and stored_item != redacted_item
                        for stored_item, redacted_item in zip(stored, redacted, strict=False)
                    ):
                        raise HiddenFieldMetadataError
                    continue
                stored_index = stored_by_key[key]
            else:
                if index >= len(stored):
                    continue
                if incoming_item != redacted[index]:
                    if stored[index] != redacted[index] and (len(stored) != 1 or len(incoming) != 1):
                        # Without an identifier, a changed row can only be
                        # matched safely when it is the sole row in the list.
                        raise HiddenFieldMetadataError
                    if stored[index] == redacted[index]:
                        continue
                stored_index = index
            incoming[index] = _restore_redacted_value(incoming_item, stored[stored_index], redacted[stored_index])
    return incoming


def _structured_row_identity(value: object) -> tuple[str, str] | None:
    if isinstance(value, dict):
        for key in ("id", "key", "name", "header"):
            candidate = value.get(key)
            if isinstance(candidate, str):
                return key, candidate
    return None


def _ensure_shared_graph_execution_unchanged(incoming_data: dict, stored_data: dict) -> None:
    """Allow canvas layout edits while keeping a restored-key graph executable as stored."""
    if {key: value for key, value in incoming_data.items() if key not in {"nodes", "viewport"}} != {
        key: value for key, value in stored_data.items() if key not in {"nodes", "viewport"}
    }:
        raise HiddenFieldMetadataError
    incoming_nodes = incoming_data.get("nodes")
    stored_nodes = stored_data.get("nodes")
    if not isinstance(incoming_nodes, list) or not isinstance(stored_nodes, list):
        raise HiddenFieldMetadataError
    if any(
        not isinstance(node, dict) or not isinstance(node.get("id"), str) for node in (*incoming_nodes, *stored_nodes)
    ):
        raise HiddenFieldMetadataError
    incoming_by_id = {node["id"]: node for node in incoming_nodes}
    stored_by_id = {node["id"]: node for node in stored_nodes}
    if (
        len(incoming_by_id) != len(incoming_nodes)
        or len(stored_by_id) != len(stored_nodes)
        or incoming_by_id.keys() != stored_by_id.keys()
    ):
        raise HiddenFieldMetadataError
    for node_id, incoming_node in incoming_by_id.items():
        stored_node = stored_by_id[node_id]
        if {key: value for key, value in incoming_node.items() if key not in _CANVAS_LAYOUT_KEYS} != {
            key: value for key, value in stored_node.items() if key not in _CANVAS_LAYOUT_KEYS
        }:
            raise HiddenFieldMetadataError


def strip_flow_secrets(flow: dict, *, known_variable_names: Collection[str] = frozenset()) -> dict:
    """Return a copy of a serialized flow *envelope* with persisted secrets removed.

    ``strip_secret_field_values`` scrubs a bare flow-data mapping; export paths
    hold the surrounding flow dict (``{"name": ..., "data": {...}}``) instead.
    This wrapper keeps those call sites on the metadata-driven scrubber rather
    than the legacy :func:`remove_api_keys`, which only nulled fields that were
    both ``password``-marked *and* named like an API key.

    Fields bound to a global variable (``load_from_db``) keep the variable
    *name*, not the secret, so the importing instance can resolve the
    credential by that name. A bound value is kept only when it names one of
    ``known_variable_names`` (the flow owner's existing global variables), so a
    literal secret behind a stale ``load_from_db`` flag is nulled even when it
    is shaped like a name. The empty default nulls every bound value.

    The returned envelope is a shallow copy whose ``data`` is detached, so the
    caller never mutates the ORM-backed payload it serialized from.
    """
    if not isinstance(flow, dict) or "data" not in flow:
        return flow
    scrubbed = dict(flow)
    scrubbed["data"] = strip_secret_field_values_in_place(
        deepcopy(flow["data"]),
        variable_references=set(),
        known_variable_names=known_variable_names,
    )
    return scrubbed


def _is_variable_reference(value: object) -> bool:
    """Return whether a ``load_from_db`` value looks like a global-variable name.

    A bound field stores the referenced variable's *name* in ``value``, not the
    secret itself. Values that cannot be a name — empty, oversized, control
    characters, a non-string, a URL carrying credentials, or a token issued
    under a well-known credential prefix — are treated as raw secrets instead.

    Variable names are freeform, so this check narrows the blast radius of a
    mislabelled field rather than eliminating it: a secret whose text is shaped
    like an ordinary name is indistinguishable from a real reference here, and
    a legitimate name shaped like a known credential is rejected fail-closed.
    The primary signal is the ``load_from_db`` metadata, which the editor keeps
    in step with whether a value is a name or a literal; these additional shape
    checks deliberately fail closed when that metadata and the value disagree.
    """
    if not isinstance(value, str) or not value.strip():
        return False
    if len(value) > _VARIABLE_REFERENCE_MAX_LENGTH:
        return False
    if any(ord(character) < _ASCII_CONTROL_CUTOFF or ord(character) == _ASCII_DELETE for character in value):
        return False
    if _CREDENTIAL_VALUE_PATTERN.match(value.strip()):
        return False
    return not _contains_url_credentials(value)


def _check_variable_reference(
    value: object, known_variable_names: Collection[str] | None, required_field: str | None = None
) -> bool:
    """Return whether a ``load_from_db`` value is kept as a variable-name reference.

    ``known_variable_names`` restricts preserved values to names of existing
    global variables. ``None`` keeps every value that passes the shape check.
    When a location is supplied, a nonempty unresolved binding raises there.
    """
    if _is_variable_reference(value) and (known_variable_names is None or value in known_variable_names):
        return True
    if required_field is not None and value:
        raise UnresolvedVariableBindingError(required_field)
    return False


def _contains_url_credentials(value: str) -> bool:
    """Return whether a URL contains userinfo or secret-named parameters.

    ``urlsplit`` parses any string, not just URLs: component ``code``, a
    Markdown template, or a regex ``pattern`` all parse without error, and
    text after a bare ``#`` is read as the fragment. A comment merely
    mentioning "password" was therefore misread as a credential-bearing query
    parameter. A URL has no inner whitespace, while code and prose do, so only
    whitespace-free text (after trimming its ends) is treated as a URL.
    """
    candidate = value.strip()
    if not candidate or any(character.isspace() for character in candidate):
        return False
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return True
    return any(
        is_secret_name(key)
        for component in (parsed.query, parsed.fragment)
        for key, _ in parse_qsl(component, keep_blank_values=True)
    )


def _curl_contains_credentials(command: str) -> bool:
    from lfx.base.curl.parse import normalize_newlines

    try:
        tokens = split(normalize_newlines(command.strip()))
    except ValueError:
        return True
    if not tokens or "curl" not in tokens[0]:
        return True

    header_options = {"-H", "--header"}
    body_options = {
        "-d",
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-ascii",
        "--data-urlencode",
        "--json",
        "--url-query",
        "-F",
        "--form",
        "--form-string",
    }
    url_options = {"-x", "--proxy", "--url"}
    # Options known to carry nothing secret; a value-taking one consumes its argument.
    safe_value_options = {"-X", "--request", "-A", "--user-agent", "-e", "--referer", "-m", "--max-time"}
    safe_value_options |= {"--connect-timeout", "--retry", "--max-redirs", "-o", "--output"}
    safe_flags = set("sSLkivfGIN") | {"--location", "--silent", "--show-error", "--insecure", "--include"}
    safe_flags |= {"--verbose", "--fail", "--get", "--head", "--compressed", "--http1.1", "--http2"}
    value_options = header_options | body_options | url_options
    short_options = value_options | {"-X", "-A", "-e", "-m", "-o"}
    arguments = iter(tokens[1:])
    for token in arguments:
        if not token.startswith("-"):
            if _curl_url_contains_credentials(token):
                return True
            continue
        option, separator, value = token.partition("=")
        if token[2:] and token[:2] in short_options:
            option, separator, value = token[:2], "=", token[2:]
        if option in safe_value_options:
            if not separator:
                next(arguments, "")
            continue
        if option in safe_flags or (
            not token.startswith("--") and len(token) > 1 and all(flag in safe_flags for flag in token[1:])
        ):
            continue
        if option not in value_options:
            # Fail closed: an option this check does not know may carry a credential
            # (-u, -E cert:pass, --oauth2-bearer, a netrc file), so the command is refused.
            return True
        if not separator:
            value = next(arguments, "")
        if option in header_options:
            name, _, header_value = value.partition(":")
            if header_value.strip() and (is_secret_name(name) or is_credential_header_name(name)):
                return True
        elif option in body_options:
            if _curl_body_contains_credentials(value):
                return True
        elif _curl_url_contains_credentials(value):
            return True
    return False


def _curl_url_contains_credentials(value: str) -> bool:
    candidate = value if "://" in value or value.startswith("//") else f"//{value}"
    return _contains_url_credentials(candidate)


def _curl_body_contains_credentials(body: str) -> bool:
    try:
        structured = loads(body)
        return _strip_structured_secret_values_in_place(deepcopy(structured)) != structured
    except JSONDecodeError:
        return any(is_secret_name(key) for key, _ in parse_qsl(body)) or _contains_url_credentials(body)
    except RecursionError:
        return True


def _structured_container_frame(value: object):
    """Prepare one mutable container for bounded, in-place traversal."""
    if isinstance(value, dict):
        discriminator = next(
            (value.get(key) for key in ("key", "name", "header") if is_secret_name(value.get(key))),
            None,
        )
        if discriminator is not None and "value" in value:
            value["value"] = None
        return value, iter(value), True
    if isinstance(value, list):
        return value, iter(range(len(value))), False
    return None


def _set_aside_model_key_pointers(field: dict) -> list[tuple[dict, str]]:
    """Set aside API key argument names that match the server's provider mapping."""
    if field.get("_input_type") != "ModelInput" or not isinstance(field.get("value"), list):
        return []
    pointers = []
    for model in field["value"]:
        if not isinstance(model, dict):
            continue
        metadata = model.get("metadata")
        provider = model.get("provider")
        if not isinstance(metadata, dict) or not isinstance(provider, str):
            continue
        provider_id = provider_id_for(provider)
        if provider_id is None or (canonical_provider := provider_name_for_id(provider_id)) is None:
            continue
        expected = get_provider_param_mapping(canonical_provider).get(_MODEL_KEY_POINTER, "api_key")
        if metadata.get(_MODEL_KEY_POINTER) == expected:
            pointers.append((metadata, metadata.pop(_MODEL_KEY_POINTER)))
    return pointers


def _strip_structured_secret_values_in_place(value: object) -> object:
    """Iteratively null secret-named values without copying wide subtrees."""
    if isinstance(value, str) and _contains_url_credentials(value):
        return None
    root_frame = _structured_container_frame(value)
    if root_frame is None:
        return value

    frames = [root_frame]
    while frames:
        container, keys, classify_keys = frames[-1]
        try:
            key = next(keys)
        except StopIteration:
            frames.pop()
            continue

        if classify_keys and is_secret_name(key):
            container[key] = None
            continue
        nested_value = container[key]
        if isinstance(nested_value, str) and _contains_url_credentials(nested_value):
            container[key] = None
            continue
        nested_frame = _structured_container_frame(nested_value)
        if nested_frame is not None:
            frames.append(nested_frame)
    return value


def _cell_loads_from_db(row_metadata: object, column: str) -> bool | None:
    """Return one row's explicit ``load_from_db`` choice for a column.

    Mirrors ``cell_load_from_db`` in ``lfx.interface.initialize.loading``: a row
    may override its schema column per cell, so the two must agree on which
    cells resolve to a variable and which hold a literal. ``None`` means the row
    records no choice, so the runtime keeps the literal if the lookup misses.
    """
    if isinstance(row_metadata, dict):
        return bool(row_metadata[column]) if column in row_metadata else None
    if isinstance(row_metadata, list):
        return column in row_metadata
    return None


def _table_reference_columns(field: dict) -> frozenset[str]:
    """Return table columns whose cells hold global-variable name references."""
    schema = field.get("table_schema")
    if not isinstance(schema, list):
        return frozenset()
    return frozenset(
        column["name"]
        for column in schema
        if isinstance(column, dict) and column.get("load_from_db") and isinstance(column.get("name"), str)
    )


def _strip_table_rows_in_place(
    field: dict,
    reference_columns: frozenset[str],
    variable_references: set[str],
    known_variable_names: Collection[str] | None = None,
    required_field: str | None = None,
    *,
    declares_variables: bool = True,
) -> None:
    """Strip table rows while preserving valid ``load_from_db`` column references.

    ``declares_variables`` says whether the caller publishes a manifest of the names it
    kept. A shared read does not, so there an unbound cell stays hidden rather than being
    judged by the entry's spelling -- it may hold the owner's variable name. Gating on
    the manifest rather than on ``required_field`` is what lets an export keep a plain
    row too: ``required_field`` is set only while packaging a deployment, so a flow
    download emptied every unmarked row of a column marked ``load_from_db``.
    """
    rows = field.get("value")
    if not isinstance(rows, list):
        field["value"] = _strip_structured_secret_values_in_place(rows)
        return
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            rows[index] = _strip_structured_secret_values_in_place(row)
            continue
        # Detach the per-cell metadata so the generic scrub cannot null an entry
        # keyed by a secret-named column and silently turn a reference cell into
        # a literal one for the deployment target.
        row_metadata = row.pop(_TABLE_LOAD_FROM_DB_FIELDS, None)
        preserved: dict[str, str | None] = {}
        for column in reference_columns & row.keys():
            cell = row[column]
            bound = _cell_loads_from_db(row_metadata, column)
            # A legacy row without an override may also hold a literal.
            required_cell = (
                f"{required_field}, row {index + 1}, column '{column}'"
                if required_field is not None and bound
                else None
            )
            # Whenever the caller declares the names it kept, leave an unmarked literal to
            # the row scrub below. It keeps an Accept header and clears a literal
            # Authorization header.
            if bound is not False and _check_variable_reference(cell, known_variable_names, required_cell):
                variable_references.add(cell)
                preserved[column] = cell
            elif (
                not declares_variables
                or bound is True
                # A row marked literal goes to the row scrub too. The editor marks every value
                # typed into the cell that way, ``Accept: application/json`` included, and a
                # literal credential was already bound to a variable when the flow was saved.
                # Only a string can be a credential or a name; a number or flag stays as typed.
                or (bound is None and isinstance(cell, str) and not _is_variable_reference(cell))
            ):
                preserved[column] = None
        _strip_structured_secret_values_in_place(row)
        row.update(preserved)
        if row_metadata is not None:
            row[_TABLE_LOAD_FROM_DB_FIELDS] = row_metadata


# A flag argument whose name itself names a credential kind - ``--token x`` or
# ``--api-key=x`` - carries the secret positionally, where ``strip_config_secrets``
# cannot see it (it only rewrites the ``env``/``headers`` maps and drops ``--headers``
# triples). Case-insensitive because CLIs are not consistent about casing.
_MCP_SECRET_FLAG_PATTERN = re.compile(
    r"^--?[A-Za-z0-9_-]*(key|token|secret|password|passwd|auth|credential)[A-Za-z0-9_-]*(=.*)?$",
    re.IGNORECASE,
)


def _mcp_reference_names_known_variable(value: str, known_variable_names: Collection[str]) -> bool:
    """Return whether an ``env``/``headers`` reference names one of the owner's variables.

    Only called once ``_mcp_config_secrets._is_variable_reference`` has confirmed
    ``value`` is a bare ``MCP_*`` reference or a ``{{NAME}}`` placeholder - the two
    shapes the deploy target can resolve. A bare reference names itself; a
    placeholder names its inner ``NAME``.
    """
    placeholder_match = _mcp_config_secrets.PLACEHOLDER_PATTERN.match(value)
    name = value[2:-2].strip() if placeholder_match else value
    return name in known_variable_names


def _mcp_config_is_clean(config: dict, name: str, known_variable_names: Collection[str] | None = None) -> bool:
    """Return whether an MCP ``config`` is provably free of secrets, verbatim.

    Deliberately conservative: this only ever widens what gets kept behind an
    explicit opt-in (see ``keep_mcp_config`` on ``_strip_template_field_value``),
    so any shape it cannot positively clear the config on is treated as unclean.
    The caller then nulls the config rather than keep something unverified.

    ``known_variable_names``, when given, additionally requires every ``env``/
    ``headers`` reference to name one of the caller's real global variables
    (see ``_mcp_reference_names_known_variable``), so a literal secret shaped
    like an ``MCP_*`` name or a ``{{NAME}}`` placeholder cannot escape a strict
    snapshot just because it is shaped like a reference. ``None`` keeps the
    shape-only check, matching ``_check_variable_reference``'s default for other
    secret fields.
    """
    # strip_config_secrets rewrites env/headers entries and drops secret-bearing
    # args and top-level fields; "found" means it had to change something.
    _, _, found = _mcp_config_secrets.strip_config_secrets(config, name)
    if found:
        return False

    # Anything the general structured scrubber (secret-named keys, nested or
    # top-level) would null - e.g. a top-level "token" or a nested
    # "auth.client_secret" - means the config is not provably clean. env/headers
    # are checked separately below because a reference value there is expected
    # and must not be nulled by the generic key-name heuristic.
    sanitized = {key: value for key, value in config.items() if key not in ("env", "headers")}
    before = deepcopy(sanitized)
    _strip_structured_secret_values_in_place(sanitized)
    if sanitized != before:
        return False

    for map_name in ("env", "headers"):
        values = config.get(map_name)
        if values is None:
            continue
        if not isinstance(values, dict):
            return False
        for header_key, value in values.items():
            is_non_secret_header = (
                map_name == "headers"
                and isinstance(header_key, str)
                and header_key.lower() in _mcp_config_secrets.NON_SECRET_HEADERS
            )
            if is_non_secret_header or not value:
                continue
            if not isinstance(value, str) or not _mcp_config_secrets._is_variable_reference(value):  # noqa: SLF001
                return False
            if known_variable_names is not None and not _mcp_reference_names_known_variable(
                value, known_variable_names
            ):
                return False

    args = config.get("args")
    if args is not None:
        if not isinstance(args, list):
            return False
        for item in args:
            if not isinstance(item, str):
                continue
            stripped_item = item.strip()
            if _contains_url_credentials(item) or _MCP_SECRET_FLAG_PATTERN.match(stripped_item):
                return False

    for key, value in config.items():
        if key in ("env", "headers"):
            continue
        if isinstance(value, str) and _contains_url_credentials(value):
            return False

    return True


def _strip_template_field_value(
    field: dict,
    variable_references: set[str] | None = None,
    known_variable_names: Collection[str] | None = None,
    *,
    keep_mcp_config: bool = False,
    required_field: str | None = None,
    field_name: str = "",
) -> None:
    """Strip a template field according to metadata and value shape."""
    field_type = str(field.get("type") or "").lower()
    if field_type == "connection_ref":
        # Connection handles are non-secret deployment references. Validate the
        # shape before preserving one so a malformed legacy value does not get
        # mistaken for a deployable connection requirement.
        value = field.get("value")
        if value in (None, ""):
            return
        try:
            from lfx.integrations.models import ConnectionRef

            field["value"] = ConnectionRef.parse(value).to_handle()
        except (TypeError, ValueError):
            field["value"] = None
        return

    if variable_references is not None and field.get("load_from_db"):
        # A bound field stores the global-variable *name*, not the secret, so a
        # deployment target can re-resolve the credential it provisions under
        # that name. The owner lookup keeps an unverified name out of the package.
        value = field.get("value")
        if value in (None, ""):
            # Nothing bound and nothing to hide; leave the shape alone, as the password branch below does.
            return
        if not isinstance(value, (dict, list)):
            if _check_variable_reference(value, known_variable_names, required_field):
                variable_references.add(value)
            else:
                field["value"] = None
            return
        if required_field is not None and value:
            raise UnresolvedVariableBindingError(required_field)

    value = field.get("value")
    if field_name == "curl_input" and isinstance(value, str) and value.strip() and _curl_contains_credentials(value):
        if required_field is not None:
            raise UncarriedCredentialError(required_field)
        field["value"] = None
        return

    if field.get("password") or is_secret_name(field.get("name")):
        # An already-empty or absent value carries no secret. Nulling it
        # anyway would turn a missing ``value`` key into an explicit ``None``
        # one, or ``""`` into ``None`` - a shape change a strict snapshot
        # reads as scrubbing having removed something and refuses to capture.
        if field.get("value") not in (None, ""):
            if required_field is not None:
                raise UncarriedCredentialError(required_field)
            field["value"] = None
        return

    input_type = str(field.get("_input_type") or "").lower()
    if field_type == "mcp" or input_type == "mcpinput":
        value = field.get("value")
        if not isinstance(value, dict):
            field["value"] = None
            return
        name = value.get("name")
        preserved: dict[str, object] = {}
        if name:
            preserved["name"] = name
        # Every caller gets name-only by default, matching every other secret
        # field: the config is kept only for the one caller that opts in and
        # only when it is provably clean, never re-stripped and handed back.
        # An unclean config is nulled explicitly (not omitted) so a strict
        # snapshot sees the change against the original and refuses to capture.
        config = value.get("config")
        if keep_mcp_config and isinstance(config, dict):
            preserved["config"] = (
                config if _mcp_config_is_clean(config, str(name or ""), known_variable_names) else None
            )
        field["value"] = preserved or None
        return

    # Packaging refuses a credential it would drop rather than ship a flow that runs without it.
    before = deepcopy(field.get("value")) if required_field is not None else None
    reference_columns = _table_reference_columns(field)
    if reference_columns:
        # A shared read has no variable manifest. Even an ordinary-looking
        # column name can hold the owner's variable name, so hide every bound
        # cell rather than relying on the column's spelling to classify it.
        _strip_table_rows_in_place(
            field,
            reference_columns,
            variable_references if variable_references is not None else set(),
            known_variable_names if variable_references is not None else frozenset(),
            required_field,
            declares_variables=variable_references is not None,
        )
    else:
        kept = (
            _set_aside_bound_dict_entries(field, variable_references, known_variable_names, required_field)
            if variable_references is not None and _is_dict_field(field)
            else []
        )
        kept += _strip_catalog_settings_in_place(field, variable_references, known_variable_names, required_field)
        pointers = _set_aside_model_key_pointers(field)
        field["value"] = _strip_structured_secret_values_in_place(field.get("value"))
        for container, slot, name in kept:
            container[slot] = name
        for metadata, pointer in pointers:
            metadata[_MODEL_KEY_POINTER] = pointer
    if required_field is not None and _emptied_a_value(before, field.get("value")):
        raise UncarriedCredentialError(required_field)


def _set_aside_bound_dict_entries(
    field: dict,
    variable_references: set[str],
    known_variable_names: Collection[str] | None,
    required_field: str | None,
) -> list[tuple[dict, str, str]]:
    """Declare the dict entries bound to a variable and return them, for restoring after the scrub."""
    bound = field.get(DICT_LOAD_FROM_DB_KEYS)
    if not isinstance(bound, list):
        return []
    kept: list[tuple[dict, str, str]] = []
    for container, slot, entry in _dict_entries(field.get("value")):
        if entry not in bound:
            continue
        cell = container.get(slot)
        location = f"{required_field}, entry '{entry}'" if required_field is not None else None
        if _check_variable_reference(cell, known_variable_names, location):
            variable_references.add(cell)
            kept.append((container, slot, cell))
    return kept


def _registry_templates() -> dict[str, dict]:
    """Map each registry component type (and alias) to its template, as the catalog runtime resolves rows."""
    from lfx.interface.components import component_cache
    from lfx.utils.component_aliases import get_component_type_aliases

    with component_cache.state_lock:
        all_types = component_cache.all_types_dict if component_cache.all_types_ready else None
    templates: dict[str, dict] = {}
    for components in (all_types or {}).values():
        for name, data in components.items() if isinstance(components, dict) else ():
            template = data.get("template") if isinstance(data, dict) else None
            if isinstance(template, dict):
                for alias in get_component_type_aliases(name, data):
                    templates.setdefault(alias, template)
    return templates


def _strip_catalog_settings_in_place(
    field: dict,
    variable_references: set[str] | None,
    known_variable_names: Collection[str] | None,
    required_field: str | None,
) -> list[tuple[dict, str, str]]:
    """Null Agent tool-catalog settings by their component's field metadata, as for node fields.

    Returns the ``settings_load_from_db`` references kept, for restoring after the name-based scrub.
    A setting the server has no template field for (unknown type, registry not loaded) is nulled
    when it is a string: the runtime ignores it, and it may be a secret.
    """
    rows = field.get("value")
    if field.get("_input_type") != "ToolCatalogInput" or not isinstance(rows, list):
        return []
    templates = _registry_templates()
    kept: list[tuple[dict, str, str]] = []
    for row in rows:
        settings = row.get("settings") if isinstance(row, dict) else None
        if not isinstance(settings, dict):
            continue
        template = templates.get(str(row.get("component_type")))
        listed = row.get("settings_load_from_db")
        for name, value in settings.items():
            if value in (None, ""):
                if value == "":
                    # Nothing to hide; restored after the name-based scrub so a strict capture sees no change.
                    kept.append((settings, name, value))
                continue
            if variable_references is not None and isinstance(listed, list) and name in listed:
                location = f"{required_field}, tool '{row.get('id')}', setting '{name}'" if required_field else None
                if not isinstance(value, (dict, list)) and _check_variable_reference(
                    value, known_variable_names, location
                ):
                    variable_references.add(value)
                    kept.append((settings, name, value))
                else:
                    settings[name] = None
                continue
            template_field = template.get(name) if isinstance(template, dict) else None
            if (isinstance(template_field, dict) and template_field.get("password")) or (
                not isinstance(template_field, dict) and isinstance(value, str)
            ):
                settings[name] = None
        if variable_references is None and isinstance(template, dict):
            # An absent setting runs its template default, which a node shows (and a scrub nulls) as its value.
            for name, template_field in template.items():
                if (
                    name not in settings
                    and isinstance(template_field, dict)
                    and not template_field.get("tool_mode")
                    and template_field.get("value") not in (None, "")
                    and (template_field.get("password") or is_secret_name(template_field.get("name") or name))
                ):
                    settings[name] = None
    return kept


def _restore_catalog_request_references(
    source_rows: object, sanitized_rows: object, request_variables: Mapping[str, object]
) -> None:
    """Restore tool-catalog variable names the request supplies, as for a node's ``load_from_db`` field.

    Names come only from the stored row (listed in its ``settings_load_from_db``) or, for a setting
    left at its default, from the server's template; a reference in the request is never taken.
    """
    if not isinstance(source_rows, list) or not isinstance(sanitized_rows, list):
        return
    templates: dict[str, dict] | None = None
    sanitized_by_id = {
        row["id"]: row for row in sanitized_rows if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    for row in source_rows:
        target = (
            sanitized_by_id.get(row.get("id")) if isinstance(row, dict) and isinstance(row.get("id"), str) else None
        )
        settings = row.get("settings") if target is not None else None
        target_settings = target.get("settings") if target is not None else None
        if not isinstance(settings, dict) or not isinstance(target_settings, dict):
            continue
        listed = row.get("settings_load_from_db")
        for name in listed if isinstance(listed, list) else ():
            value = settings.get(name) if isinstance(name, str) else None
            if isinstance(value, str) and value in request_variables:
                target_settings[name] = value
        for name in [name for name in target_settings if name not in settings and target_settings[name] is None]:
            templates = _registry_templates() if templates is None else templates
            field = (templates.get(str(row.get("component_type"))) or {}).get(name)
            default = field.get("value") if isinstance(field, dict) and field.get("load_from_db") else None
            if isinstance(default, str) and default in request_variables:
                # Unset again, so the row runs its default reference and resolves the request's value.
                del target_settings[name]


def _emptied_a_value(before: object, after: object) -> bool:
    """Whether scrubbing replaced a non-empty value with nothing, walked without recursion."""
    pairs = [(before, after)]
    while pairs:
        old, new = pairs.pop()
        # Keep walking past an emptied container that held nothing: a credential beside it
        # still has to be found.
        if isinstance(old, dict):
            if isinstance(new, dict):
                pairs.extend((value, new.get(key)) for key, value in old.items())
            elif new is None and any(old.values()):
                return True
        elif isinstance(old, list):
            if isinstance(new, list) and len(new) == len(old):
                pairs.extend(zip(old, new, strict=True))
            elif new is None and old:
                return True
        # A credential is never falsy, so an empty string, 0 or False dropped is no loss.
        elif old and new is None:
            return True
    return False


def is_secret_header_name(header_name: object) -> bool:
    """Whether a header name reads as a credential rather than as routing data.

    Both halves of the Headers-box handling are held to this, so a header rewritten at
    save time is the same one kept and declared at packaging.
    """
    return is_secret_name(header_name)


def mcp_header_scope(server_name: str) -> str:
    """The scope a Headers box's variables are named under, apart from the server's own.

    Both the box and the server config can set the same header, and the box exists
    precisely to override it. Naming them alike gave them one variable, and whichever
    was written last won -- the config, in practice, so the override was silently
    discarded and the component authenticated with the value it was meant to replace.

    Both sides derive the name from here so they cannot drift.
    """
    return f"{server_name} header override"


def iter_mcp_header_cells(headers: object):
    """Yield ``(set_value, header_name, value)`` for either shape of a Headers box.

    The input is a ``DictInput(is_list=True)``, so the canvas stores it either as a
    mapping or as a list of ``{"key", "value"}`` rows, and the component reads both at
    run time. Anything that handles one shape and not the other silently misses half the
    flows people actually have.
    """
    for _, set_value, name, value in _iter_indexed_mcp_header_cells(headers):
        yield set_value, name, value


def _iter_indexed_mcp_header_cells(headers: object):
    if isinstance(headers, dict):
        for index, (name, value) in enumerate(list(headers.items()), start=1):
            yield index, (lambda new, _name=name: headers.__setitem__(_name, new)), name, value
    elif isinstance(headers, list):
        for index, row in enumerate(headers, start=1):
            if isinstance(row, dict) and "key" in row and "value" in row:
                yield index, (lambda new, _row=row: _row.__setitem__("value", new)), row["key"], row["value"]


def _is_mcp_header_reference(value: object, server_name: str, header_name: str) -> bool:
    """Accept this server/header's generated aliases, including older unsuffixed names."""
    expected = _mcp_config_secrets.variable_name_for(mcp_header_scope(server_name), header_name)
    if value == expected:
        return True
    return (
        isinstance(value, str)
        and value.startswith(f"{expected}_")
        and re.fullmatch(r"[0-9a-f]{32}", value[len(expected) + 1 :]) is not None
    )


def _strip_mcp_header_field(
    template: dict,
    variable_references: set[str] | None,
    known_variable_names: Collection[str] | None = None,
    required_field: str | None = None,
) -> dict | None:
    """Scrub an MCP component's own Headers box, keeping the names save time wrote.

    That box overrides the server's headers, so it is a real place to put auth. Saving
    the flow moves a literal out of it and leaves a generated variable name.
    The generic walk below would null that name
    again with nothing declared to put it back, and the deployed flow would send no
    header at all -- silently, which is how this was found.

    Only generated names for this server and header are kept, with an owner-variable
    check when available. Returns the field it handled so the caller skips it, or ``None``
    when this node has no MCP server and the generic rules apply as before.
    """
    server_field = template.get("mcp_server")
    field = template.get("headers")
    if not isinstance(server_field, dict) or not isinstance(field, dict):
        return None
    server_value = server_field.get("value")
    headers = field.get("value")
    if not isinstance(server_value, dict) or not isinstance(headers, (dict, list)):
        return None
    name = server_value.get("name")
    server_name = name if isinstance(name, str) and name else "server"
    preserved: list[tuple[Callable[[object], None], object]] = []
    for index, set_value, header_name, value in _iter_indexed_mcp_header_cells(headers):
        # Credential-named headers only, which is the rule the save side is held to as
        # well so the two agree. Treating every header outside `NON_SECRET_HEADERS` as a
        # credential swept up ordinary routing headers: `X-Tenant: acme` became a
        # variable an operator then had to provision for a value that is not a secret.
        if not is_secret_name(header_name):
            continue
        if (
            variable_references is not None
            and _is_mcp_header_reference(value, server_name, str(header_name))
            and (known_variable_names is None or value in known_variable_names)
        ):
            variable_references.add(value)
            preserved.append((set_value, value))
        elif _mcp_config_secrets.variable_reference_name(value) is not None:
            if required_field is not None:
                location = f"row {index}, column 'value'" if isinstance(headers, list) else f"header {index}"
                required_header = f"{required_field}, {location}"
                raise UnresolvedVariableBindingError(required_header)
            # A reference that is not this server and header's own: a stale name left by
            # a rename, say. Clear it explicitly so a strict snapshot cannot silently omit
            # its requirement, and a shared read cannot expose the binding.
            set_value(None)
    # Lift the references out, scrub everything else the ordinary way, put them back.
    # Skipping the generic pass outright would lose what it catches beyond a secret-named
    # key: a credential inside a URL under an innocent key, and secrets nested deeper in
    # a value. Same shape as `_strip_table_rows_in_place`.
    for set_value, _ in preserved:
        set_value(None)
    _strip_structured_secret_values_in_place(headers)
    for set_value, value in preserved:
        set_value(value)
    return field


def _strip_secrets_from_nodes(
    nodes: list,
    variable_references: set[str] | None = None,
    known_variable_names: Collection[str] | None = None,
    *,
    keep_mcp_config: bool = False,
    reject_unknown_bindings: bool = False,
) -> None:
    """Iteratively strip secret values from regular and grouped flow nodes."""
    node_frames = [iter(nodes)]
    while node_frames:
        try:
            node = next(node_frames[-1])
        except StopIteration:
            node_frames.pop()
            continue
        if not isinstance(node, dict):
            continue
        node_data = node.get("data")
        if not isinstance(node_data, dict):
            continue
        node_inner = node_data.get("node")
        if not isinstance(node_inner, dict):
            continue
        template = node_inner.get("template")
        if isinstance(template, dict):
            node_id = node.get("id")
            node_location = f" on node '{node_id}'" if isinstance(node_id, str) and node_id else ""
            handled = _strip_mcp_header_field(
                template,
                variable_references,
                known_variable_names,
                f"'headers'{node_location}" if reject_unknown_bindings else None,
            )
            for key, value in template.items():
                if isinstance(value, dict) and value is not handled:
                    _strip_template_field_value(
                        value,
                        variable_references,
                        known_variable_names,
                        keep_mcp_config=keep_mcp_config,
                        required_field=f"'{key}'{node_location}" if reject_unknown_bindings else None,
                        field_name=key,
                    )

        flow = node_inner.get("flow")
        if isinstance(flow, dict):
            nested_flow_data = flow.get("data")
            if isinstance(nested_flow_data, dict):
                nested_nodes = nested_flow_data.get("nodes")
                if isinstance(nested_nodes, list):
                    node_frames.append(iter(nested_nodes))


# Namespace for variables minted from a table cell, kept apart from the ``MCP_`` names
# so an operator reading the required-variables manifest can tell where each one came
# from and which screen to edit to change it.
TABLE_VARIABLE_PREFIX = "TABLE_"


def iter_node_templates(flow_data: dict | None, flow_id: UUID | None = None):
    """Yield every node template with a stable per-node namespace, subflows included.

    The namespace is derived from the node id rather than minted fresh, so re-saving the
    same canvas rewrites a cell to the name it already had instead of creating a new
    global variable on every autosave.
    """
    if not isinstance(flow_data, dict):
        return
    frames = [(flow_id or uuid4(), iter(flow_data.get("nodes") or []))]
    while frames:
        try:
            parent_scope, nodes = frames[-1]
            node = next(nodes)
        except StopIteration:
            frames.pop()
            continue
        if not isinstance(node, dict):
            continue
        node_data = node.get("data")
        if not isinstance(node_data, dict):
            continue
        inner = node_data.get("node")
        if not isinstance(inner, dict):
            continue
        node_id = node.get("id")
        # A node id is stable across autosaves. Nest its namespace so identical ids
        # inside separate subflows cannot collide. Id-less legacy nodes get isolation.
        scope = uuid5(parent_scope, node_id) if isinstance(node_id, str) and node_id else uuid4()

        template = inner.get("template")
        if isinstance(template, dict):
            yield template, scope

        nested = inner.get("flow")
        if isinstance(nested, dict):
            nested_data = nested.get("data")
            if isinstance(nested_data, dict) and isinstance(nested_data.get("nodes"), list):
                frames.append((scope, iter(nested_data["nodes"])))


def _row_credential_entry(row: dict) -> str | None:
    """The row's own entry name, when that name reads as a credential.

    Mirrors ``_structured_container_frame``, which nulls a row's value when its
    ``key``/``name``/``header`` is secret-named. Binding has to key off exactly the same
    rows: bind fewer and packaging still destroys a credential with nothing declared to
    put it back, bind more and an operator is asked to provision ``Accept``.
    """
    return next(
        (str(row[key]) for key in ("key", "name", "header") if key in row and is_secret_name(row[key])),
        None,
    )


def _mark_cell_bound(row: dict, column: str) -> None:
    """Record the per-row ``load_from_db`` choice the runtime and the scrubber both read."""
    metadata = row.get(_TABLE_LOAD_FROM_DB_FIELDS)
    if isinstance(metadata, list):
        if column not in metadata:
            metadata.append(column)
        return
    if not isinstance(metadata, dict):
        metadata = {}
        row[_TABLE_LOAD_FROM_DB_FIELDS] = metadata
    metadata[column] = True


# Namespace for variables minted from a dict entry (Cloudflare or Kafka headers, Kafka client
# config), kept apart from table and MCP names for the same reason those are kept apart.
DICT_VARIABLE_PREFIX = "DICT_"
_DICT_VARIABLE_REFERENCE = re.compile(rf"{DICT_VARIABLE_PREFIX}[A-Z0-9_]+_[0-9A-F]{{8}}_[0-9A-F]{{32}}")

# Field-level record of which entries of a dict field name a variable. A dict entry has no
# room for a per-entry marker the way a table row does, so the field carries the list.
DICT_LOAD_FROM_DB_KEYS = "load_from_db_keys"  # pragma: allowlist secret


def _is_dict_field(field: dict) -> bool:
    # The two types ``_handle_dict_field`` loads, so a bound entry of either is resolved at run time.
    return str(field.get("type") or "").lower() in {"dict", "nesteddict"}


def _dict_entries(value: object) -> list[tuple[dict, str, str]]:
    """Each entry of a dict field as (container, slot, entry name), in every shape a DictInput saves.

    A plain mapping, a list of one-key mappings, or a list of ``{"key", "value"}`` rows, which
    is what ``_handle_dict_field`` flattens at run time, so the three must be read alike.
    """
    if isinstance(value, dict):
        return [(value, key, key) for key in value if isinstance(key, str)]
    entries: list[tuple[dict, str, str]] = []
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            if "key" in item and "value" in item and isinstance(item["key"], str):
                entries.append((item, "value", item["key"]))
            else:
                entries.extend((item, key, key) for key in item if isinstance(key, str))
    return entries


def _dict_variable_name(field_name: str, entry: str, scope: UUID) -> str:
    name = _mcp_config_secrets.variable_name_for(
        f"{field_name}_{entry}", "value", prefix=DICT_VARIABLE_PREFIX, max_slug=_mcp_config_secrets.MAX_SLUG_LENGTH
    )
    return f"{name}_{scope.hex.upper()}"


def _bind_dict_credentials(field_name: str, field: dict, scope: UUID) -> dict[str, str]:
    """Move a literal typed under a credential-named dict key into a variable, as a table cell is.

    Recognize generated references even if the editor dropped the marker or the flow was copied.
    A new literal is stored under the current node's deterministic name.
    """
    variables: dict[str, str] = {}
    bound: set[str] = set()
    for container, slot, entry in _dict_entries(field.get("value")):
        cell = container.get(slot)
        if not isinstance(cell, str) or not cell.strip() or not is_secret_name(entry):
            continue
        if _DICT_VARIABLE_REFERENCE.fullmatch(cell):
            bound.add(entry)
            continue
        name = _dict_variable_name(field_name, entry, scope)
        variables[name] = cell
        container[slot] = name
        bound.add(entry)
    if bound:
        field[DICT_LOAD_FROM_DB_KEYS] = sorted(bound)
    else:
        field.pop(DICT_LOAD_FROM_DB_KEYS, None)
    return variables


def bind_table_credentials_in_place(flow_data: dict | None, *, flow_id: UUID | None = None) -> dict[str, str]:
    """Rewrite a literal credential typed into a bindable table cell to a variable name.

    Without this, packaging nulls the cell and declares nothing: the deployed flow calls
    its API with an empty header, the call fails with 401, and the deploy still reported
    ready. Binding at save time is what carries the credential across -- packaging keeps
    the name, the manifest requires it, and the deploy is refused until the target has it.
    The same shape the MCP server config already uses, so the two stay comparable.

    Only columns a component marked ``load_from_db`` in its ``table_schema`` are touched,
    so a component opts in through its own schema rather than being named here.

    Returns the name to value map that has to be persisted for the rewritten cells to
    resolve. Nothing is written to the database: the caller stages it alongside the flow
    so a rolled-back save cannot leave a flow pointing at a variable that never existed.

    A credential whose text is shaped like an ordinary variable name is indistinguishable
    from a real reference here, so such a value is left alone. That is the same limit
    ``_is_variable_reference`` already documents, and it narrows the gap rather than
    closing it.
    """
    variables: dict[str, str] = {}
    for template, scope in iter_node_templates(flow_data, flow_id):
        for field_name, field in template.items():
            if isinstance(field, dict) and _is_dict_field(field):
                # An MCP Tools node's Headers box is bound under MCP names by
                # ``extract_and_strip_mcp_secrets``, keyed on its server; leave it to that.
                if not (field_name == "headers" and "mcp_server" in template):
                    variables.update(_bind_dict_credentials(field_name, field, scope))
                continue
            if not isinstance(field, dict) or not isinstance(field.get("value"), list):
                continue
            columns = _table_reference_columns(field)
            if not columns:
                continue
            for row in field["value"]:
                if not isinstance(row, dict):
                    continue
                entry = _row_credential_entry(row)
                if entry is None:
                    continue
                for column in sorted(columns):
                    cell = row.get(column)
                    if not isinstance(cell, str) or not cell.strip():
                        continue
                    # Skip only a cell that already holds something a variable name could
                    # be. The row marker alone was the wrong signal in both directions: a
                    # credential typed over a bound cell was left in the flow row in
                    # plaintext, and a cell the editor marked as a literal was rewritten
                    # anyway. The value is the evidence; the marker only records what the
                    # editor last saw. A credential-named cell holding a literal is always
                    # moved out, which does overrule an explicit "keep this literal", and is
                    # the intended trade: the alternative saves the secret in the clear.
                    bound = _cell_loads_from_db(row.get(_TABLE_LOAD_FROM_DB_FIELDS), column)
                    if bound is not False and _is_variable_reference(cell):
                        continue
                    name = _mcp_config_secrets.variable_name_for(
                        f"{field_name}_{entry}",
                        column,
                        prefix=TABLE_VARIABLE_PREFIX,
                        max_slug=_mcp_config_secrets.MAX_SLUG_LENGTH,
                    )
                    # Upper, like every name ``variable_name_for`` mints: a request may send a
                    # variable under ``global_var_alias``, which lowercases, so two names that
                    # differ only in case would arrive as one header.
                    scoped = f"{name}_{scope.hex.upper()}"
                    variables[scoped] = cell
                    row[column] = scoped
                    _mark_cell_bound(row, column)
    return variables


def strip_secret_field_values_in_place(
    flow_data: dict | None,
    *,
    variable_references: set[str] | None = None,
    known_variable_names: Collection[str] | None = None,
    keep_mcp_config: bool = False,
    reject_unknown_bindings: bool = False,
) -> dict | None:
    """Scrub a detached flow-data mapping in place with bounded traversal memory.

    By default every secret-bearing value is nulled, including the names of
    global variables bound via ``load_from_db`` — the right contract for
    anonymous consumers such as the public-flow endpoint. Deployment packaging
    and flow/project export pass ``variable_references``: fields (and table
    cells) that the runtime resolves from the database then keep their
    variable-*name* values, and every preserved name is added to the set so the
    caller can emit a required-variables manifest.

    Only values the runtime would look up are preserved — a table cell the row
    marks as not loading from the database holds the literal secret, so it is
    nulled like any other. Values that cannot be a variable name are nulled
    too, but that shape check narrows rather than closes the gap: a flow whose
    ``load_from_db`` metadata is wrong can still carry a raw secret shaped like
    an ordinary name. Callers that can list the owner's global variables pass
    ``known_variable_names`` to close it: only values naming one of those
    variables are then preserved. Deployment archives set ``reject_unknown_bindings``
    to refuse a reference that would otherwise be silently cleared. In table
    cells without a row override, archives also keep ordinary literals
    after scrubbing the row for secrets.

    An MCP server field is always reduced to its ``name`` (or nulled if it has
    none) regardless of ``variable_references`` - a deploy target does not need
    the config to reference the server by name, and handing it out by default
    would leak whatever a flow saved before save-time MCP stripping still
    embeds. ``keep_mcp_config=True`` is the single, explicit opt-in for a
    caller that both needs the config and can fail closed on it: the config
    is kept only when it is provably free of secrets, and nulled outright
    otherwise so a strict snapshot sees the change and refuses to capture it.
    """
    if not flow_data:
        return flow_data
    nodes = flow_data.get("nodes")
    if isinstance(nodes, list):
        _strip_secrets_from_nodes(
            nodes,
            variable_references,
            known_variable_names,
            keep_mcp_config=keep_mcp_config,
            reject_unknown_bindings=reject_unknown_bindings,
        )
    return flow_data


__all__ = [
    "API_WORDS",
    "TABLE_VARIABLE_PREFIX",
    "HiddenFieldMetadataError",
    "UnresolvedVariableBindingError",
    "bind_table_credentials_in_place",
    "has_api_terms",
    "iter_node_templates",
    "remove_api_keys",
    "restore_request_variable_references",
    "strip_flow_secrets",
    "strip_secret_field_values",
    "strip_secret_field_values_in_place",
]
