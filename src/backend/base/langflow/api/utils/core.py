from __future__ import annotations

import json as _json
import re
from datetime import timedelta
from enum import Enum
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import quote

from fastapi import Depends, HTTPException, Path, Query
from fastapi_pagination import Params
from lfx.base.mcp.constants import GLOBAL_VARIABLE_PLACEHOLDER_PATTERN
from lfx.log.logger import logger
from lfx.services.deps import injectable_session_scope, injectable_session_scope_readonly
from lfx.utils import flow_code as _flow_code
from lfx.utils.validate_cloud import raise_error_if_astra_cloud_disable_component
from sqlmodel.ext.asyncio.session import AsyncSession

from langflow.services.auth.utils import get_current_active_user, get_current_active_user_mcp
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.user.model import User
from langflow.services.store.utils import get_lf_version_from_pypi
from langflow.utils import flow_secrets as _flow_secrets
from langflow.utils.constants import LANGFLOW_GLOBAL_VAR_HEADER_PREFIX

if TYPE_CHECKING:
    from collections.abc import Mapping

    from langflow.services.store.schema import StoreComponentCreate


API_WORDS = _flow_secrets.API_WORDS
normalize_code_for_import = _flow_code.normalize_code_for_import
has_api_terms = _flow_secrets.has_api_terms
remove_api_keys = _flow_secrets.remove_api_keys
strip_flow_secrets = _flow_secrets.strip_flow_secrets
strip_secret_field_values = _flow_secrets.strip_secret_field_values
strip_secret_field_values_in_place = _flow_secrets.strip_secret_field_values_in_place

EMPTY_FILE_DETAIL = "Empty file not allowed"
MAX_PAGE_SIZE = 50
MIN_PAGE_SIZE = 1
# Mirrors the `le` ceiling fastapi_pagination.Params puts on `size`; MAX_PAGE_SIZE (50) stays the
# default when size is absent, not a bound.
PARAMS_MAX_PAGE_SIZE = 100

# Bounds are declared on the query because a bound violated inside the dependency (when Params is
# built) escapes the route's try/except and reaches the app-wide Exception handler as a 500;
# declaring it here lets FastAPI reject it as 422 like routes that depend on Params directly.
PageQuery = Annotated[int | None, Query(ge=MIN_PAGE_SIZE)]
SizeQuery = Annotated[int | None, Query(ge=MIN_PAGE_SIZE, le=PARAMS_MAX_PAGE_SIZE)]

CurrentActiveUser = Annotated[User, Depends(get_current_active_user)]
CurrentActiveMCPUser = Annotated[User, Depends(get_current_active_user_mcp)]
# DbSession with auto-commit for write operations.
# ``scope="function"`` is load-bearing: a dependency with yield defaults to
# request scope, whose exit stack FastAPI unwinds *after* the response has been
# sent to the client. The auto-commit lives in that teardown, so at request
# scope a handler answers 201 with a row id that is not committed yet and a
# client that immediately reads it back can get a 404. Function scope runs the
# teardown right after the endpoint returns and before the response is sent, so
# the write is durable by the time the caller holds the id.
# Every Depends(injectable_session_scope) site must carry the same scope: the
# scope is part of FastAPI's dependency cache key, so a mixed set would resolve
# two distinct sessions per request instead of one shared session.
#
# Consequence to respect when writing a streaming route: the session is closed
# once the handler returns, so anything running later -- a StreamingResponse
# body, a BackgroundTask -- must open its own ``session_scope()`` rather than
# capture this one. ORM objects loaded during the request (``current_user``
# included) are detached by then; reading already-loaded columns is safe because
# the session maker sets ``expire_on_commit=False``, but touching a relationship
# raises DetachedInstanceError.
DbSession = Annotated[AsyncSession, Depends(injectable_session_scope, scope="function")]
# DbSessionReadOnly for read-only operations (no auto-commit, reduces lock contention).
# Deliberately left at the default request scope: it never commits, so there is no
# write-visibility window to close, and keeping it request-scoped avoids detaching
# ORM objects that read-only streaming routes may still be reading from.
DbSessionReadOnly = Annotated[AsyncSession, Depends(injectable_session_scope_readonly)]


async def release_db_transaction(session: AsyncSession) -> None:
    """End the session's current transaction before long-running work.

    A handler that awaits a model, tool, or workflow after its DB reads must
    not keep the transaction from those reads open for the wait: the session
    would pin a pooled connection for the whole run (on Postgres as
    ``idle in transaction``, which a nonzero
    ``idle_in_transaction_session_timeout`` kills mid-run). Committing ends
    the transaction and returns the connection to the pool; any later DB work
    on the same session begins a fresh short transaction, and the dependency
    teardown's final commit becomes a no-op.
    """
    await session.commit()


def _get_validated_path_segment(value: str, *, label: str = "name") -> str:
    """Validate a path segment to prevent path traversal attacks."""
    if ".." in value or "/" in value or "\\" in value:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {label}. Use a simple {label} without directory paths or '..'.",
        )
    return value


def _get_validated_file_name(file_name: str = Path()) -> str:
    return _get_validated_path_segment(file_name, label="file name")


def _get_validated_folder_name(folder_name: str = Path()) -> str:
    return _get_validated_path_segment(folder_name, label="folder name")


ValidatedFileName = Annotated[str, Depends(_get_validated_file_name)]
ValidatedFolderName = Annotated[str, Depends(_get_validated_folder_name)]

# Message to raise if we're in an Astra cloud environment and a component or endpoint is not supported
disable_endpoint_in_astra_cloud_msg = "This endpoint is not supported in Astra cloud environment."


class EventDeliveryType(str, Enum):
    STREAMING = "streaming"
    DIRECT = "direct"
    POLLING = "polling"


def _get_provider_from_template(template: dict) -> str | None:
    """Return provider name from template's model field, if any."""
    model_field = template.get("model")
    if not isinstance(model_field, dict):
        return None
    raw = model_field.get("value")
    if isinstance(raw, list) and len(raw) > 0 and isinstance(raw[0], dict):
        return raw[0].get("provider")
    return None


# ---------------------------------------------------------------------------
# Export normalisation
# ---------------------------------------------------------------------------

# Top-level fields that vary between instances / users without changing logic.
_VOLATILE_TOP_LEVEL: frozenset[str] = frozenset(
    {"updated_at", "created_at", "user_id", "folder_id", "access_type", "gradient"}
)

# Node-level fields that track UI interaction state (position, drag, selection).
_VOLATILE_NODE_FIELDS: frozenset[str] = frozenset({"positionAbsolute", "dragging", "selected"})


def _split_code_to_lines(flow: dict) -> None:
    """In-place: split code template field values from strings to line arrays.

    Converts ``template.<field>.value`` from a single string to a
    ``list[str]`` (one element per line) when the field type is ``"code"``.
    This gives git line-level diffs instead of a single opaque blob.
    """
    for node in flow.get("data", {}).get("nodes", []):
        template = node.get("data", {}).get("node", {}).get("template", {})
        if not isinstance(template, dict):
            continue
        for field_data in template.values():
            if not isinstance(field_data, dict):
                continue
            if field_data.get("type") == "code":
                value = field_data.get("value")
                if isinstance(value, str):
                    # split("\n") — not splitlines() — so that the trailing newline
                    # is preserved as a final empty string, keeping the round-trip
                    # lossless: "\n".join(s.split("\n")) == s for any string s.
                    field_data["value"] = value.split("\n")


def normalize_flow_for_export(flow: dict) -> dict:
    """Return a git-friendly, deterministic copy of a flow dict.

    Applied to every flow before it is written into a download ZIP.

    Transformations
    ---------------
    * Strips volatile top-level fields (``updated_at``, ``created_at``,
      ``user_id``, ``folder_id``, ``access_type``, ``gradient``) — these
      change between instances / users without affecting flow logic.
    * Strips node UI-state fields (``positionAbsolute``, ``dragging``,
      ``selected``) — these change on every canvas interaction.
    * Converts ``template.<field>.value`` strings to ``list[str]`` for
      ``type == "code"`` fields, enabling line-level git diffs.

    Key sorting is handled at serialisation time via
    ``orjson_dumps(sort_keys=True)``.
    """
    import copy

    flow = copy.deepcopy(flow)

    # Strip volatile top-level metadata
    for key in _VOLATILE_TOP_LEVEL:
        flow.pop(key, None)

    # Strip node UI state
    for node in flow.get("data", {}).get("nodes", []):
        for key in _VOLATILE_NODE_FIELDS:
            node.pop(key, None)

    # Code → line arrays
    _split_code_to_lines(flow)

    return flow


def build_input_keys_response(langchain_object, artifacts):
    """Build the input keys response."""
    input_keys_response = {
        "input_keys": dict.fromkeys(langchain_object.input_keys, ""),
        "memory_keys": [],
        "handle_keys": artifacts.get("handle_keys", []),
    }

    # Set the input keys values from artifacts
    for key, value in artifacts.items():
        if key in input_keys_response["input_keys"]:
            input_keys_response["input_keys"][key] = value
    # If the object has memory, that memory will have a memory_variables attribute
    # memory variables should be removed from the input keys
    if hasattr(langchain_object, "memory") and hasattr(langchain_object.memory, "memory_variables"):
        # Remove memory variables from input keys
        input_keys_response["input_keys"] = {
            key: value
            for key, value in input_keys_response["input_keys"].items()
            if key not in langchain_object.memory.memory_variables
        }
        # Add memory variables to memory_keys
        input_keys_response["memory_keys"] = langchain_object.memory.memory_variables

    if hasattr(langchain_object, "prompt") and hasattr(langchain_object.prompt, "template"):
        input_keys_response["template"] = langchain_object.prompt.template

    return input_keys_response


def validate_is_component(flows: list[Flow]) -> list[Flow]:
    """Return flows with ``is_component`` inferred from flow data when unset.

    Note: mutates the ORM instances in-place because SQLAlchemy requires
    mutation for dirty-tracking.  This is an intentional exception to the
    immutability guideline — creating copies would detach them from the session.
    """
    for flow in flows:
        if not flow.data or flow.is_component is not None:
            continue

        is_component = get_is_component_from_data(flow.data)
        if is_component is not None:
            flow.is_component = is_component
        else:
            flow.is_component = len(flow.data.get("nodes", [])) == 1
    return flows


def get_is_component_from_data(data: dict):
    """Returns True if the data is a component."""
    return data.get("is_component")


async def check_langflow_version(component: StoreComponentCreate) -> None:
    from langflow.utils.version import get_version_info

    __version__ = get_version_info()["version"]

    if not component.last_tested_version:
        component.last_tested_version = __version__

    langflow_version = await get_lf_version_from_pypi()
    if langflow_version is None:
        raise HTTPException(status_code=500, detail="Unable to verify the latest version of Langflow")
    if langflow_version != component.last_tested_version:
        await logger.awarning(
            f"Your version of Langflow ({component.last_tested_version}) is outdated. "
            f"Please update to the latest version ({langflow_version}) and try again."
        )


def format_elapsed_time(elapsed_time: float) -> str:
    """Format elapsed time to a human-readable format coming from perf_counter().

    - Less than 1 second: returns milliseconds
    - Less than 1 minute: returns seconds rounded to 1 decimal
    - 1 minute or more: returns minutes and seconds
    """
    delta = timedelta(seconds=elapsed_time)
    if delta < timedelta(seconds=1):
        milliseconds = round(delta / timedelta(milliseconds=1))
        return f"{milliseconds} ms"

    if delta < timedelta(minutes=1):
        seconds = round(elapsed_time, 1)
        unit = "second" if seconds == 1 else "seconds"
        return f"{seconds} {unit}"

    minutes = delta // timedelta(minutes=1)
    seconds = round((delta - timedelta(minutes=minutes)).total_seconds(), 1)
    minutes_unit = "minute" if minutes == 1 else "minutes"
    seconds_unit = "second" if seconds == 1 else "seconds"
    return f"{minutes} {minutes_unit}, {seconds} {seconds_unit}"


def format_syntax_error_message(exc: SyntaxError) -> str:
    """Format a SyntaxError message for returning to the frontend."""
    if exc.text is None:
        return f"Syntax error in code. Error on line {exc.lineno}"
    return f"Syntax error in code. Error on line {exc.lineno}: {exc.text.strip()}"


def get_causing_exception(exc: BaseException) -> BaseException:
    """Get the causing exception from an exception.

    Walks the ``__cause__`` chain to the root, but stops at a bundle-shim
    ``ModuleNotFoundError`` whose curated "components moved to ..." message is
    raised ``from`` the raw ``No module named '<x>'`` it wraps, so the curated
    message wins instead of unwrapping past it to the bare cause underneath.
    """
    # A raw import error reads "No module named '<x>'"; anything else is a
    # curated message (e.g. a bundle shim) that should win over its cause.
    if isinstance(exc, ModuleNotFoundError) and not str(exc).startswith("No module named"):
        return exc
    if getattr(exc, "__cause__", None):
        return get_causing_exception(exc.__cause__)
    return exc


def format_exception_message(exc: Exception) -> str:
    """Format an exception message for returning to the frontend."""
    # We need to check if the __cause__ is a SyntaxError
    # If it is, we need to return the message of the SyntaxError
    from lfx.utils.exceptions import module_not_found_hint

    causing_exception = get_causing_exception(exc)
    if isinstance(causing_exception, SyntaxError):
        return format_syntax_error_message(causing_exception)
    hint = module_not_found_hint(causing_exception)
    if hint is not None:
        return hint
    return str(exc)


def get_top_level_vertices(graph, vertices_ids):
    """Retrieves the top-level vertices from the given graph based on the provided vertex IDs.

    Args:
        graph (Graph): The graph object containing the vertices.
        vertices_ids (list): A list of vertex IDs.

    Returns:
        list: A list of top-level vertex IDs.

    """
    top_level_vertices = []
    for vertex_id in vertices_ids:
        vertex = graph.get_vertex(vertex_id)
        if vertex.parent_is_top_level:
            top_level_vertices.append(vertex.parent_node_id)
        else:
            top_level_vertices.append(vertex_id)
    return top_level_vertices


def parse_exception(exc):
    """Parse the exception message."""
    if hasattr(exc, "body"):
        return exc.body["message"]
    return str(exc)


def get_suggestion_message(outdated_components: list[str]) -> str:
    """Get the suggestion message for the outdated components."""
    count = len(outdated_components)
    if count == 0:
        return "The flow contains no outdated components."
    if count == 1:
        return (
            "The flow contains 1 outdated component. "
            f"We recommend updating the following component: {outdated_components[0]}."
        )
    components = ", ".join(outdated_components)
    return (
        f"The flow contains {count} outdated components. We recommend updating the following components: {components}."
    )


def parse_value(value: Any, input_type: str) -> Any:
    """Helper function to parse the value based on input type."""
    if value == "":
        return {} if input_type == "DictInput" else value
    if input_type == "IntInput":
        return int(value) if value is not None else None
    if input_type == "FloatInput":
        return float(value) if value is not None else None
    if input_type == "DictInput":
        if isinstance(value, dict):
            return value
        try:
            parsed = _json.loads(value) if value is not None else {}
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}
    return value


def custom_params(page: PageQuery = None, size: SizeQuery = None):
    if page is None and size is None:
        return None
    return Params(page=page or MIN_PAGE_SIZE, size=size or MAX_PAGE_SIZE)


# Well-known authentication headers that can be propagated to nested MCP calls
# when ``include_auth_headers=True`` is passed. These are stored under their
# lowercase header names so that nested server configs can reference them
# directly, e.g. ``{"x-api-key": "x-api-key"}`` in the MCP server headers config.
_AUTH_HEADERS_TO_PROPAGATE = frozenset({"x-api-key", "authorization"})
# The request-variable names MCP gives the caller's own credentials.
AUTH_HEADER_VARIABLE_NAMES = _AUTH_HEADERS_TO_PROPAGATE


def extract_global_variables_from_headers(headers, *, include_auth_headers: bool = False) -> dict[str, str]:
    """Extract global variables from HTTP headers.

    By default, only headers with the ``X-LANGFLOW-GLOBAL-VAR-*`` prefix are
    extracted. When ``include_auth_headers=True``, the well-known authentication
    headers ``x-api-key`` and ``authorization`` are additionally captured under
    their lowercase names so that nested MCP server configs can reference them
    directly (e.g. ``{"x-api-key": "x-api-key"}``).

    SECURITY NOTE: Only pass ``include_auth_headers=True`` from MCP call sites
    (see ``api/v1/mcp_projects.py``). On non-MCP routes such as ``/run`` and
    ``/workflow``, ``x-api-key`` is Langflow's own authentication key — exposing
    it in ``request_variables`` would make it readable by any component that
    reads the graph context.

    Args:
        headers: HTTP headers object (e.g., from FastAPI Request.headers).
        include_auth_headers: When True, also extract well-known authentication
            headers (``x-api-key``, ``authorization``) under their lowercase
            names. Should only be set by MCP request handlers that need to
            propagate these values to nested MCP calls.

    Returns:
        Dictionary mapping variable names to their values.

    Example:
        headers = {"X-LANGFLOW-GLOBAL-VAR-API-KEY": "secret", "x-api-key": "mykey"}
        extract_global_variables_from_headers(headers)
        # Returns: {"API-KEY": "secret"}
        extract_global_variables_from_headers(headers, include_auth_headers=True)
        # Returns: {"API-KEY": "secret", "x-api-key": "mykey"}
    """
    variables: dict[str, str] = {}

    try:
        for header_name, header_value in headers.items():
            header_lower = header_name.lower()
            if header_lower.startswith(LANGFLOW_GLOBAL_VAR_HEADER_PREFIX):
                var_name = header_lower[len(LANGFLOW_GLOBAL_VAR_HEADER_PREFIX) :].upper()
                variables[var_name] = header_value
            elif include_auth_headers and header_lower in _AUTH_HEADERS_TO_PROPAGATE:
                variables[header_lower] = header_value
    except Exception as exc:  # noqa: BLE001
        # Log the error but don't raise - we want to continue execution
        logger.exception("Failed to extract global variables from headers: %s", exc)

    return variables


def _referenced_auth_header_variables(value: object) -> set[str]:
    """Auth-header variable names a flow reads, as a whole value or a ``{{name}}`` placeholder."""
    if isinstance(value, str):
        names = {match.group(1) for match in GLOBAL_VARIABLE_PLACEHOLDER_PATTERN.finditer(value)}
        names.add(value)
        return names & _AUTH_HEADERS_TO_PROPAGATE
    if isinstance(value, dict):
        # In a key/value row (``[{"key": "x-api-key", "value": ...}]``) the key is the header's
        # name, not a variable it reads; only the value can reference one.
        skip = "key" if "key" in value and "value" in value else None
        return set().union(*(_referenced_auth_header_variables(child) for name, child in value.items() if name != skip))
    if isinstance(value, list):
        return set().union(*(_referenced_auth_header_variables(child) for child in value))
    return set()


def without_unreferenced_auth_header_variables(flow_data: object, variables: dict[str, str]) -> dict[str, str]:
    """Ignore auth headers in the override check unless the saved graph references them."""
    unreferenced = _AUTH_HEADERS_TO_PROPAGATE - _referenced_auth_header_variables(flow_data)
    return {name: value for name, value in variables.items() if name not in unreferenced}


def without_auth_header_variables(variables: Mapping[str, str]) -> dict[str, str]:
    """Keep captured transport credentials out of the execution variables."""
    return {name: value for name, value in variables.items() if name not in _AUTH_HEADERS_TO_PROPAGATE}


def raise_error_if_astra_cloud_env():
    """Raise an error if we're in an Astra cloud environment."""
    try:
        raise_error_if_astra_cloud_disable_component(disable_endpoint_in_astra_cloud_msg)
    except Exception as e:
        raise HTTPException(status_code=403, detail=str(e)) from e


_FORBIDDEN_HEADER_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def build_content_disposition(filename: str) -> str:
    """Build a RFC 5987-compliant Content-Disposition header value.

    Strips ASCII control chars (CR/LF/NUL/etc.) to prevent header injection,
    then produces a dual-param header: an ASCII fallback (with backslash and
    double-quote escaped per RFC 6266 §4.1) and a percent-encoded UTF-8 param
    so both legacy and modern clients receive an unambiguous filename.
    """
    safe_filename = _FORBIDDEN_HEADER_CHARS.sub("_", filename)
    ascii_fallback = safe_filename.encode("ascii", "replace").decode("ascii").replace("\\", "\\\\").replace('"', '\\"')
    encoded = quote(safe_filename, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"
