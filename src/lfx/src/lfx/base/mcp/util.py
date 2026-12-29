import asyncio
import builtins
import contextlib
import inspect
import json
import os
import re
import shlex
import shutil
import sys
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from types import UnionType
from typing import Annotated, Any, TypedDict, Union, get_args, get_origin
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from anyio import ClosedResourceError
from httpx import codes as httpx_codes
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import ArgsSchema, StructuredTool, ToolException
from mcp import ClientSession
from mcp.shared.exceptions import McpError
from mcp.types import CancelledNotification, CancelledNotificationParams, ClientNotification, PaginatedRequestParams
from pydantic import AliasChoices, BaseModel, SkipValidation

from lfx.base.agents.utils import maybe_unflatten_dict
from lfx.base.mcp import security as mcp_security
from lfx.base.mcp.constants import (
    GLOBAL_VARIABLE_PLACEHOLDER_PATTERN,
    MAX_MCP_SERVER_NAME_LENGTH,
    MAX_MCP_TOOL_NAME_LENGTH,
)
from lfx.base.mcp.pinned import PinnedServerSpec, enforce_pinned_tools
from lfx.base.mcp.security import (
    AGENTIC_MCP_MODULE,
    AGENTIC_USER_ID_ENV_VAR,
    validate_mcp_stdio_config,
)
from lfx.base.mcp.source_policy import CMD_TOKEN_TRANSFORM_CHARS
from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed
from lfx.log.logger import logger
from lfx.observability import outbound_call_span
from lfx.schema.data import Data
from lfx.schema.json_schema import create_input_schema_from_json_schema
from lfx.services.deps import get_settings_service
from lfx.services.variable.exceptions import RuntimeVariableError
from lfx.utils.async_helpers import run_until_complete
from lfx.utils.ssrf_httpx import validate_strict_url_for_ssrf_or_raise
from lfx.utils.ssrf_protection import is_connector_ssrf_validation_enabled, validate_and_resolve_url
from lfx.utils.ssrf_transport import SSRFProtectedTransport, pin_host_for_url
from lfx.utils.url_redaction import redact_urls_in_text, sanitize_url_for_display

MCP_TOOL_SPAN_NAME = "mcp.tool.call"
HTTP_ERROR_STATUS_CODE = httpx_codes.BAD_REQUEST  # HTTP status code for client errors

# HTTP status codes used in validation
HTTP_BAD_REQUEST = 400
HTTP_NOT_FOUND = 404
HTTP_METHOD_NOT_ALLOWED = 405
HTTP_NOT_ACCEPTABLE = 406
HTTP_TOO_MANY_REQUESTS = 429
HTTP_INTERNAL_SERVER_ERROR = 500
HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403

# Backward-compatible exports; the canonical policy lives in lfx.base.mcp.security.
DANGEROUS_MCP_ENV_VARS = mcp_security.DANGEROUS_MCP_ENV_VARS
is_dangerous_mcp_env_var = mcp_security.is_dangerous_mcp_env_var

# Minimum cleanup interval to prevent tight-loop CPU spin if settings return 0 or fail.
_MCP_CLEANUP_INTERVAL_MIN = 30  # seconds
_SESSION_VALIDATION_TIMEOUT_FLOOR = 10.0
# Mirrors the McpSettings.mcp_server_timeout default. Only used when the settings object lacks
# the field or carries a non-positive value, so a misconfiguration cannot resurrect a shorter cap.
_SESSION_INIT_TIMEOUT_FALLBACK = 60.0
_CANCEL_NOTIFICATION_TIMEOUT = 5.0
_REQUEST_CAPTURE_LOCK_ATTR = "_lfx_tool_request_capture_lock"


def _validate_mcp_stdio_env(env: dict[str, str] | None) -> dict[str, str]:
    """Backward-compatible env-only wrapper around the shared stdio policy."""
    validate_mcp_stdio_config(None, None, env)
    return env or {}


def _get_mcp_setting(key: str, default: Any = None) -> Any:
    """Read MCP settings from settings service (no cache — settings may change)."""
    settings = get_settings_service().settings
    return getattr(settings, key, default)


def _resolve_mcp_tool_execution_timeout(tool_execution_timeout: float | None) -> float:
    """Resolve MCP tool execution timeout from explicit input or MCP settings.

    Priority for picking the timeout:
    1. `tool_execution_timeout`: Custom UI override directly on the component (Highest).
    2. Global Settings: The maximum value between `mcp_tool_execution_timeout`
       and `mcp_server_timeout` from global settings.
    3. Fallback: 180.0 seconds if no custom or global settings exist (Lowest).

    Negative values are treated as unset (use system default) because
    ``asyncio.wait_for`` immediately raises ``TimeoutError`` for any timeout < 0.
    """
    if tool_execution_timeout is not None and float(tool_execution_timeout) > 0:
        return float(tool_execution_timeout)

    configured = _get_mcp_setting("mcp_tool_execution_timeout", None)
    mcp_server_timeout = _get_mcp_setting("mcp_server_timeout", None)

    configured_timeouts = [float(value) for value in (configured, mcp_server_timeout) if value is not None]
    return max(configured_timeouts) if configured_timeouts else 180.0


def get_session_validation_timeout() -> float:
    """Derive a fast session health-check timeout from the configured connection budget."""
    connect_timeout = _get_mcp_setting("mcp_server_timeout", None)
    if connect_timeout is None:
        return _SESSION_VALIDATION_TIMEOUT_FLOOR
    return max(_SESSION_VALIDATION_TIMEOUT_FLOOR, float(connect_timeout) / 3.0)


def get_session_init_timeout() -> float:
    """Budget for a new transport session to finish ``initialize``.

    Derived from ``mcp_server_timeout`` so the inner readiness wait in the session
    creators and the outer ``connect_to_server`` budget are the same number. This used
    to be a hardcoded 30 s, which silently capped ``LANGFLOW_MCP_SERVER_TIMEOUT`` at 30
    and, on the ``run_tool`` path (no outer connect budget), was the real connect limit.

    Non-positive values are treated as unset, like ``_resolve_mcp_tool_execution_timeout``,
    because ``asyncio.wait_for`` fails immediately for any timeout <= 0.
    """
    connect_timeout = _get_mcp_setting("mcp_server_timeout", None)
    if connect_timeout is None or float(connect_timeout) <= 0:
        return _SESSION_INIT_TIMEOUT_FALLBACK
    return float(connect_timeout)


def get_max_sessions_per_server() -> int:
    """Get maximum number of sessions per server to prevent resource exhaustion."""
    return _get_mcp_setting("mcp_max_sessions_per_server")


def get_session_idle_timeout() -> int:
    """Get 5 minutes idle timeout for sessions."""
    return _get_mcp_setting("mcp_session_idle_timeout")


def get_session_cleanup_interval() -> int:
    """Get cleanup interval in seconds, clamped to a safe minimum.

    Guard: if settings return 0, None, or a negative value the _periodic_cleanup
    loop would call asyncio.sleep(0) on every iteration, spinning at 100% CPU.
    """
    interval = _get_mcp_setting("mcp_session_cleanup_interval")
    if not interval or interval < _MCP_CLEANUP_INTERVAL_MIN:
        return _MCP_CLEANUP_INTERVAL_MIN
    return interval


# RFC 7230 compliant header name pattern: token = 1*tchar
# tchar = "!" / "#" / "$" / "%" / "&" / "'" / "*" / "+" / "-" / "." /
#         "^" / "_" / "`" / "|" / "~" / DIGIT / ALPHA
HEADER_NAME_PATTERN = re.compile(r"^[!#$%&\'*+\-.0-9A-Z^_`a-z|~]+$")

# Common allowed headers for MCP connections
ALLOWED_HEADERS = {
    "authorization",
    "accept",
    "accept-encoding",
    "accept-language",
    "cache-control",
    "content-type",
    "user-agent",
    "x-api-key",
    "x-auth-token",
    "x-custom-header",
    "x-langflow-session",
    "x-mcp-client",
    "x-requested-with",
}


def create_mcp_http_client_with_ssl_option(
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None,
    auth: httpx.Auth | None = None,
    *,
    verify_ssl: bool = True,
    pinned_ips: dict[str, list[str]] | None = None,
) -> httpx.AsyncClient:
    """Create an httpx AsyncClient with configurable SSL verification.

    This is a custom factory that extends the standard MCP client factory
    to support disabling SSL verification for self-signed certificates.

    Redirects are disabled: connector URLs are SSRF-checked once before
    connect, and following 3xx without re-validation could reach private
    or link-local hosts. Matches A2A agent client hardening.

    Args:
        headers: Optional headers to include with all requests.
        timeout: Request timeout as httpx.Timeout object.
        auth: Optional authentication handler.
        verify_ssl: Whether to verify SSL certificates (default: True).
        pinned_ips: Validated addresses for this MCP server, when protection is enabled.

    Returns:
        Configured httpx.AsyncClient instance.
    """
    kwargs: dict[str, Any] = {
        "follow_redirects": False,
        "verify": verify_ssl,
    }

    if pinned_ips:
        kwargs["transport"] = SSRFProtectedTransport(pinned_ips=pinned_ips, verify=verify_ssl)
        kwargs["trust_env"] = False

    if timeout is None:
        kwargs["timeout"] = httpx.Timeout(30.0)
    else:
        kwargs["timeout"] = timeout

    if headers is not None:
        kwargs["headers"] = headers

    if auth is not None:
        kwargs["auth"] = auth

    return httpx.AsyncClient(**kwargs)


def validate_headers(headers: dict[str, str]) -> dict[str, str]:
    """Validate and sanitize HTTP headers according to RFC 7230.

    Args:
        headers: Dictionary of header name-value pairs

    Returns:
        Dictionary of validated and sanitized headers

    Raises:
        ValueError: If headers contain invalid names or values
    """
    if not headers:
        return {}

    sanitized_headers = {}

    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            logger.warning(f"Skipping non-string header: {name}={value}")
            continue

        # Validate header name according to RFC 7230
        if not HEADER_NAME_PATTERN.match(name):
            logger.warning(f"Invalid header name '{name}', skipping")
            continue

        # Normalize header name to lowercase (HTTP headers are case-insensitive)
        normalized_name = name.lower()

        # Optional: Check against whitelist of allowed headers
        if normalized_name not in ALLOWED_HEADERS:
            # For MCP, we'll be permissive and allow non-standard headers
            # but log a warning for security awareness
            logger.debug(f"Using non-standard header: {normalized_name}")

        # Check for potential header injection attempts BEFORE sanitizing
        if "\r" in value or "\n" in value:
            logger.warning(f"Potential header injection detected in '{name}', skipping")
            continue

        # Sanitize header value - remove control characters and newlines
        # RFC 7230: field-value = *( field-content / obs-fold )
        # We'll remove control characters (0x00-0x1F, 0x7F) except tab (0x09) and space (0x20)
        sanitized_value = re.sub(r"[\x00-\x08\x0A-\x1F\x7F]", "", value)

        # Remove leading/trailing whitespace
        sanitized_value = sanitized_value.strip()

        if not sanitized_value:
            logger.warning(f"Header '{name}' has empty value after sanitization, skipping")
            continue

        sanitized_headers[normalized_name] = sanitized_value

    return sanitized_headers


def sanitize_mcp_name(name: str, max_length: int = 46) -> str:
    """Sanitize a name for MCP usage by removing emojis, diacritics, and special characters.

    Args:
        name: The original name to sanitize
        max_length: Maximum length for the sanitized name

    Returns:
        A sanitized name containing only letters, numbers, hyphens, and underscores
    """
    if not name or not name.strip():
        return ""

    # Remove emojis using regex pattern
    emoji_pattern = re.compile(
        "["
        "\U0001f600-\U0001f64f"  # emoticons
        "\U0001f300-\U0001f5ff"  # symbols & pictographs
        "\U0001f680-\U0001f6ff"  # transport & map symbols
        "\U0001f1e0-\U0001f1ff"  # flags (iOS)
        "\U00002500-\U00002bef"  # chinese char
        "\U00002702-\U000027b0"
        "\U00002702-\U000027b0"
        "\U000024c2-\U0001f251"
        "\U0001f926-\U0001f937"
        "\U00010000-\U0010ffff"
        "\u2640-\u2642"
        "\u2600-\u2b55"
        "\u200d"
        "\u23cf"
        "\u23e9"
        "\u231a"
        "\ufe0f"  # dingbats
        "\u3030"
        "]+",
        flags=re.UNICODE,
    )

    # Remove emojis
    name = emoji_pattern.sub("", name)

    # Normalize unicode characters to remove diacritics
    name = unicodedata.normalize("NFD", name)
    name = "".join(char for char in name if unicodedata.category(char) != "Mn")

    # Replace spaces and special characters with underscores
    name = re.sub(r"[^\w\s-]", "", name)  # Keep only word chars, spaces, and hyphens
    name = re.sub(r"[-\s]+", "_", name)  # Replace spaces and hyphens with underscores
    name = re.sub(r"_+", "_", name)  # Collapse multiple underscores

    # Remove leading/trailing underscores
    name = name.strip("_")

    # Ensure it starts with a letter or underscore (not a number)
    if name and name[0].isdigit():
        name = f"_{name}"

    # Convert to lowercase
    name = name.lower()

    # Truncate to max length
    if len(name) > max_length:
        name = name[:max_length].rstrip("_")

    # If empty after sanitization, provide a default
    if not name:
        name = "unnamed"

    return name


def _sanitize_server_name(name: str) -> str:
    """Sanitize a project name for use as an MCP server name, or "" if nothing is left.

    Deliberately more permissive than :func:`sanitize_mcp_name`, which also names MCP
    tools and therefore has to satisfy the ``^[a-zA-Z0-9_-]+$`` schema LLM providers
    enforce on function names. A server name is only ever a config key, so letters of
    any script are kept: stripping them collapsed every CJK, Hangul or kana name onto a
    single fallback, and the second such project then collided with the first.
    """
    kept: list[str] = []
    for original in unicodedata.normalize("NFC", name):
        base = unicodedata.normalize("NFD", original)[0]
        # Latin diacritics fold away as before, so existing Latin names keep their server name
        char = base if base.isascii() else original
        if char.isalnum() or char in "_-" or char.isspace():
            kept.append(char)
        elif unicodedata.category(char).startswith("M") and kept and not kept[-1].isascii():
            # A mark on a non-Latin letter carries meaning (Devanagari काम vs कम); on a
            # Latin letter it is a diacritic, already folded above.
            kept.append(char)
    name = "".join(kept)

    name = re.sub(r"[-\s]+", "_", name)
    name = re.sub(r"_+", "_", name)
    name = name.strip("_")

    if name and name[0].isdigit():
        name = f"_{name}"

    name = name.lower()

    # Same budget the old derivation used, so long Latin names keep their server name
    max_length = MAX_MCP_SERVER_NAME_LENGTH - 4
    if len(name) > max_length:
        name = name[:max_length].rstrip("_")

    return name


def project_mcp_server_name(project_name: str) -> str:
    """Build the MCP server name that a project's config entry is keyed by."""
    return f"lf-{_sanitize_server_name(project_name or '') or 'unnamed'}"


def _camel_to_snake(name: str) -> str:
    """Convert camelCase to snake_case."""
    import re

    # Insert an underscore before any uppercase letter that follows a lowercase letter
    s1 = re.sub("([a-z0-9])([A-Z])", r"\1_\2", name)
    return s1.lower()


def _convert_camel_case_to_snake_case(provided_args: dict[str, Any], arg_schema: type[BaseModel]) -> dict[str, Any]:
    """Convert camelCase field names to snake_case if the schema expects snake_case fields."""
    schema_fields = set(arg_schema.model_fields.keys())
    converted_args = {}

    for key, value in provided_args.items():
        # If the key already exists in schema, use it as-is
        if key in schema_fields:
            converted_args[key] = value
        else:
            # Try converting camelCase to snake_case
            snake_key = _camel_to_snake(key)
            if snake_key in schema_fields:
                converted_args[snake_key] = value
            else:
                # If neither the original nor converted key exists, keep original
                # The validation will catch this error
                converted_args[key] = value

    return converted_args


def _resolve_expected_type(annotation: Any) -> type | None:
    """Resolve the effective expected type from a Pydantic field annotation.

    Handles Union, UnionType (X | None), list, list[X]. Returns the primary
    type (dict, list, int, float, bool, str) or None if not one we normalize.
    """
    ann = annotation
    origin = get_origin(ann)
    if origin is UnionType or origin is Union:
        args = get_args(ann)
        non_none = [a for a in args if a is not type(None)]
        if non_none:
            ann = non_none[0]
            origin = get_origin(ann)
    if origin is list or ann is list:
        return list
    if origin is dict or ann is dict:
        return dict
    if ann in (int, float, bool, str):
        return ann
    return None


def _annotation_accepts_none(annotation: Any) -> bool:
    """Check if annotation accepts None (e.g. Union[X, None], X | None)."""
    origin = get_origin(annotation)
    if origin is UnionType or origin is Union:
        args = get_args(annotation)
        return type(None) in args
    return False


def _is_pydantic_model_type(annotation: Any) -> bool:
    """Check if annotation refers to a Pydantic BaseModel (possibly in Union with None)."""
    ann = annotation
    origin = get_origin(ann)
    if origin is UnionType or origin is Union:
        args = get_args(ann)
        non_none = [a for a in args if a is not type(None)]
        if non_none:
            ann = non_none[0]
    return isinstance(ann, type) and issubclass(ann, BaseModel)


def _unwrap_langflow_json_value(value: Any) -> Any:
    """Return the payload dict from Langflow JSON/Data values wired into MCP object parameters."""
    if isinstance(value, Data):
        return value.data
    return value


def _try_convert_value(value: Any, expected_type: type, field_name: str, tool_name: str) -> Any:
    """Try to convert value to expected type. Raise ValueError with clear message on failure."""

    def _err(type_desc: str, detail: str) -> ValueError:
        msg = f"Tool '{tool_name}': Parameter '{field_name}' expects {type_desc} {detail}"
        return ValueError(msg)

    expected_type_desc = expected_type.__name__

    if value is None and expected_type in (int, float, bool, dict, list):
        raise _err(expected_type_desc, "but received None.")

    if expected_type in (dict, list):
        value = _unwrap_langflow_json_value(value)

    # return correctly typed value, but handle the
    # special case of bool as this is a subclass of int
    # we'll NOT return but raise an error
    if isinstance(value, expected_type) and not (expected_type is int and isinstance(value, bool)):
        return value

    # return custom classes as is
    if expected_type not in (dict, list, int, float, bool):
        return value

    if expected_type in (dict, list):
        expected_type_desc = "object (dict)" if expected_type is dict else "array (list)"
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as e:
                raise _err(expected_type_desc, f"but received invalid JSON string {value!r}; {e}") from e
            if not isinstance(parsed, expected_type):
                raise _err(expected_type_desc, f"but JSON parsed to {type(parsed).__name__}.")
            return parsed

    elif expected_type is int:
        expected_type_desc = "integer (int)"
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError as e:
                raise _err(expected_type_desc, f"but received string: {value!r}; could not convert.") from e

    elif expected_type is float:
        expected_type_desc = "number (float)"
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value)
            except ValueError as e:
                raise _err(expected_type_desc, f"but received string: {value!r}; could not convert.") from e

    elif expected_type is bool and isinstance(value, str):
        expected_type_desc = "boolean (bool)"
        lower = value.strip().lower()
        if lower in ("true", "1", "yes"):
            return True
        if lower in ("false", "0", "no"):
            return False

    detail = f"but received {type(value).__name__}: {value!r}; could not convert."
    raise _err(expected_type_desc, detail)


def _normalize_arguments_for_mcp(
    arguments: dict[str, Any], arg_schema: type[BaseModel], tool_name: str
) -> dict[str, Any]:
    """Normalize tool arguments for MCP: try-convert when value type != schema expected type.

    Uses schema from MCP server (no guessing). On conversion failure, raises
    ValueError with clear user-facing message.
    """
    arguments = arguments.copy()
    result: dict[str, Any] = {}
    schema_field_names = set(arg_schema.model_fields.keys())
    for field_name, model_field in arg_schema.model_fields.items():
        # Resolve wire aliases before filling missing values or converting types.
        # Consume alternate spellings so extras cannot overwrite the validated
        # value when the model is serialized back to its wire names.
        if isinstance(model_field.validation_alias, AliasChoices):
            for alias in model_field.validation_alias.choices:
                if isinstance(alias, str) and alias not in schema_field_names and alias in arguments:
                    arguments.setdefault(field_name, arguments.pop(alias))
        value = arguments.get(field_name)
        if value is None:
            if not (model_field.is_required() or field_name in arguments):
                continue
            expected = _resolve_expected_type(model_field.annotation)
            if expected in (list, dict, str) and model_field.is_required():
                result[field_name] = [] if expected is list else ({} if expected is dict else "")
            elif expected in (list, dict, str) and _annotation_accepts_none(model_field.annotation):
                result[field_name] = None
            else:
                result[field_name] = value
            continue
        expected = _resolve_expected_type(model_field.annotation)
        if expected is None:
            # Nested Pydantic model (object with properties): UI/API often sends as JSON string
            if _is_pydantic_model_type(model_field.annotation):
                value = _unwrap_langflow_json_value(value)
                if isinstance(value, str):
                    try:
                        parsed = json.loads(value)
                    except json.JSONDecodeError as e:
                        msg = (
                            f"Tool '{tool_name}': Parameter '{field_name}' expects object "
                            f"but received invalid JSON string {value!r}; {e}"
                        )
                        raise ValueError(msg) from e
                    if not isinstance(parsed, dict):
                        msg = (
                            f"Tool '{tool_name}': Parameter '{field_name}' expects object "
                            f"but JSON parsed to {type(parsed).__name__}."
                        )
                        raise ValueError(msg)  # noqa: TRY004
                    value = parsed
            result[field_name] = value
            continue
        if expected is str:
            result[field_name] = value
            continue
        result[field_name] = _try_convert_value(value, expected, field_name, tool_name)
    # Preserve extra keys so Pydantic validation can report them
    result.update({k: v for k, v in arguments.items() if k not in schema_field_names})
    return result


def _handle_tool_validation_error(
    e: Exception, tool_name: str, provided_args: dict[str, Any], arg_schema: type[BaseModel]
) -> None:
    """Handle validation errors for tool arguments with detailed error messages."""
    # Check if this is a case where the tool was called with no arguments
    if not provided_args and hasattr(arg_schema, "model_fields"):
        required_fields = [name for name, field in arg_schema.model_fields.items() if field.is_required()]
        if required_fields:
            msg = (
                f"Tool '{tool_name}' requires arguments but none were provided. "
                f"Required fields: {', '.join(required_fields)}. "
                f"Please check that the LLM is properly calling the tool with arguments."
            )
            raise ValueError(msg) from e
    msg = f"Invalid input: {e}"
    raise ValueError(msg) from e


def _strip_none_recursive(obj: Any) -> Any:
    """Recursively remove None values from dicts (including inside lists).

    ``model_dump(exclude_none=True)`` handles top-level and nested-model
    None fields, but when LLMs explicitly send ``null`` for fields inside
    arrays of objects the serialised dict may still contain ``None``.
    This helper guarantees a clean payload before it reaches the MCP server.
    """
    if isinstance(obj, dict):
        return {k: _strip_none_recursive(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_strip_none_recursive(item) for item in obj]
    return obj


def _convert_mcp_result(result: Any) -> Any:
    """Convert a CallToolResult into a format LangChain agents can consume.

    - Text-only results → plain string (backward compatible).
    - Results containing images or unsupported blocks → list of LangChain
      content blocks so that vision-capable LLMs receive proper multimodal
      input instead of a raw base64 string (fixes issue #11812).
    - Unsupported block types (resource, resource_link, audio, etc.) are
      serialised as ``{"type": "text", "text": json.dumps(block)}`` so no
      content is silently dropped on the agent path.
    - Only collapses back to a plain string when every block is plain text.
    """
    if result is None:
        return ""

    content = getattr(result, "content", None)
    if not content:
        return ""

    needs_list = any(getattr(block, "type", None) != "text" for block in content)

    if not needs_list:
        # Text-only: join all text blocks into a single string (backward compat)
        return "\n".join(getattr(block, "text", "") for block in content if getattr(block, "type", None) == "text")

    # Mixed or non-text: build a list of LangChain content blocks
    blocks: list[dict] = []
    for block in content:
        block_type = getattr(block, "type", None)
        if block_type == "text":
            blocks.append({"type": "text", "text": getattr(block, "text", "")})
        elif block_type == "image":
            mime = getattr(block, "mimeType", None) or "image/png"
            data = getattr(block, "data", "")
            blocks.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{data}"},
                }
            )
        else:
            # Unsupported block type (resource, resource_link, audio, …):
            # serialise to JSON text so no content is lost on the agent path.
            try:
                raw_text = json.dumps(block.model_dump(), ensure_ascii=False)
            except AttributeError:
                raw_text = json.dumps({"type": block_type, "raw": str(block)}, ensure_ascii=False)
            blocks.append({"type": "text", "text": raw_text})
    return blocks


def _raise_if_tool_result_is_error(tool_name: str, result: Any) -> None:
    """A CallToolResult with isError=True is a FAILED call; returning it as data hides the failure.

    Enforced here (package code, shared by the component build and the agent tool path) rather
    than only in the component, because saved flows freeze component code and a pre-fix
    ``build_output`` would keep swallowing failures.
    """
    if not getattr(result, "isError", False):
        return
    content = getattr(result, "content", None) or []
    error_text = " ".join(
        getattr(block, "text", "") for block in content if getattr(block, "type", None) == "text"
    ).strip()
    msg = f"MCP tool '{tool_name}' failed: {error_text or 'no error detail provided'}"
    raise ValueError(msg)


@contextlib.contextmanager
def _failure_goes_to_the_model(tool_call_id: str | None) -> Generator[None, None, None]:
    """Turn a failed model tool call into a handled error, so the Agent does not run the tool again.

    The Agent's ToolRetryMiddleware repeats a tool that raises, and a failed call may already have sent
    or deleted something. A caller that is not a model has no tool call ID and still gets the exception.
    """
    try:
        yield
    except ValueError as e:
        if not tool_call_id:
            raise
        raise ToolException(str(e)) from e


def create_tool_coroutine(tool_name: str, arg_schema: type[BaseModel], client) -> Callable[..., Awaitable]:
    async def tool_coroutine(*args, **kwargs):
        # Get field names from the model (preserving order)
        field_names = list(arg_schema.model_fields.keys())
        provided_args = {}
        # Map positional arguments to their corresponding field names
        for i, arg in enumerate(args):
            if i >= len(field_names):
                msg = "Too many positional arguments provided"
                raise ValueError(msg)
            provided_args[field_names[i]] = arg
        # Merge in keyword arguments
        provided_args.update(kwargs)
        provided_args = _convert_camel_case_to_snake_case(provided_args, arg_schema)
        original_args = provided_args
        provided_args = _normalize_arguments_for_mcp(provided_args, arg_schema, tool_name)
        # Validate input and fill defaults for missing optional fields
        try:
            validated = arg_schema.model_validate(provided_args)
        except Exception as e:  # noqa: BLE001
            _handle_tool_validation_error(e, tool_name, original_args, arg_schema)

        try:
            # by_alias: send the server's own property names (e.g. `_user_goal`), not sanitized field names.
            arguments = _strip_none_recursive(validated.model_dump(exclude_none=True, by_alias=True))
            result = await client.run_tool(tool_name, arguments=arguments)
        except Exception as e:
            await logger.aerror(f"Tool '{tool_name}' execution failed: {e}")
            # Re-raise with more context
            msg = f"Tool '{tool_name}' execution failed: {e}"
            raise ValueError(msg) from e
        _raise_if_tool_result_is_error(tool_name, result)
        return result

    return tool_coroutine


def create_tool_func(tool_name: str, arg_schema: type[BaseModel], client) -> Callable[..., str]:
    def tool_func(*args, **kwargs):
        field_names = list(arg_schema.model_fields.keys())
        provided_args = {}
        for i, arg in enumerate(args):
            if i >= len(field_names):
                msg = "Too many positional arguments provided"
                raise ValueError(msg)
            provided_args[field_names[i]] = arg
        provided_args.update(kwargs)
        provided_args = _convert_camel_case_to_snake_case(provided_args, arg_schema)
        original_args = provided_args
        provided_args = _normalize_arguments_for_mcp(provided_args, arg_schema, tool_name)
        try:
            validated = arg_schema.model_validate(provided_args)
        except Exception as e:  # noqa: BLE001
            _handle_tool_validation_error(e, tool_name, original_args, arg_schema)

        try:
            arguments = _strip_none_recursive(validated.model_dump(exclude_none=True, by_alias=True))
            result = run_until_complete(client.run_tool(tool_name, arguments=arguments))
        except Exception as e:
            logger.error(f"Tool '{tool_name}' execution failed: {e}")
            # Re-raise with more context
            msg = f"Tool '{tool_name}' execution failed: {e}"
            raise ValueError(msg) from e
        _raise_if_tool_result_is_error(tool_name, result)
        return result

    return tool_func


def get_unique_name(base_name, max_length, existing_names):
    name = base_name[:max_length]
    if name not in existing_names:
        return name
    i = 1
    while True:
        suffix = f"_{i}"
        truncated_base = base_name[: max_length - len(suffix)]
        candidate = f"{truncated_base}{suffix}"
        if candidate not in existing_names:
            return candidate
        i += 1


def mcp_tool_base_name(flow, *, is_action: bool = False) -> str:
    """Sanitize the name a flow contributes, before truncation and de-duplication.

    ``is_action`` follows the two MCP surfaces: a project server addresses a flow by
    its action name when it has one, the global server always by the flow name.
    """
    if is_action and getattr(flow, "action_name", None):
        return sanitize_mcp_name(flow.action_name)
    return sanitize_mcp_name(flow.name)


def build_mcp_tool_name_map(flows, *, is_action: bool = False) -> dict[str, Any]:
    """Map every published MCP tool name to the flow it was published for.

    The tool name is the only thing joining ``tools/list`` to ``tools/call``: a client
    stores the string the server gave it and sends that string back. Deriving it twice
    is what let the two halves disagree -- the list path truncated to
    ``MAX_MCP_TOOL_NAME_LENGTH`` and de-duplicated collisions with a numeric suffix,
    the call path did neither, so any name past the limit was advertised and then
    refused, and a truncated name could resolve to a different flow than the one it
    was published for. Both halves read this map, which makes the round trip true by
    construction rather than by two rules staying in step.

    ``flows`` must arrive in the order the caller queries them (both call sites order by
    ``Flow.id``): the suffix a collision gets depends on which flow is seen first.
    """
    name_map: dict[str, Any] = {}
    taken: set[str] = set()
    for flow in flows:
        name = get_unique_name(mcp_tool_base_name(flow, is_action=is_action), MAX_MCP_TOOL_NAME_LENGTH, taken)
        taken.add(name)
        name_map[name] = flow
    return name_map


async def get_flow_snake_case(
    flow_name: str,
    user_id: str,
    session,
    *,
    is_action: bool | None = None,
    project_id: UUID | str | None = None,
    mcp_enabled_only: bool = False,
):
    """Resolve a published MCP tool name to the flow it was published for.

    ``flow_name`` is the name the server handed the client in ``tools/list``, which is
    the only name a client can send back. It is looked up in ``build_mcp_tool_name_map``
    rather than regenerated here: regenerating it is what made the server advertise
    names past ``MAX_MCP_TOOL_NAME_LENGTH`` and then answer "not found" for them.

    ``project_id`` and ``mcp_enabled_only`` default to the historical behavior because
    this function is public ``lfx`` surface and still backs the global MCP server, where
    user-only scoping is correct. Project-scoped callers must pass both: without them a
    tool call resolves against every flow the user owns, so an unexposed flow is
    reachable by name and two projects sharing an ``action_name`` collide on whichever
    row the planner happens to return first.
    """
    try:
        from langflow.services.database.models.flow.model import Flow
        from sqlmodel import select
    except ImportError as e:
        msg = "Langflow Flow model is not available. This feature requires the full Langflow installation."
        raise ImportError(msg) from e

    uuid_user_id = UUID(user_id) if isinstance(user_id, str) else user_id

    stmt = select(Flow).where(Flow.user_id == uuid_user_id).where(Flow.is_component == False)  # noqa: E712
    if project_id is not None:
        uuid_project_id = UUID(project_id) if isinstance(project_id, str) else project_id
        stmt = stmt.where(Flow.folder_id == uuid_project_id)
    if mcp_enabled_only:
        stmt = stmt.where(Flow.mcp_enabled == True)  # noqa: E712
    # ``action_name`` has no uniqueness constraint; without an explicit order the winner
    # is heap-order dependent and an unrelated edit can flip which flow a tool call runs.
    stmt = stmt.order_by(Flow.id)
    flows = (await session.exec(stmt)).all()

    return build_mcp_tool_name_map(flows, is_action=bool(is_action)).get(flow_name)


def _is_valid_key_value_item(item: Any) -> bool:
    """Check if an item is a valid key-value dictionary."""
    return isinstance(item, dict) and "key" in item and "value" in item


def _process_headers(
    headers: Any,
    request_variables: dict[str, str] | None = None,
    *,
    strict_variables: bool = False,
    credential_url: str | None = None,
) -> dict:
    """Process the headers input into a valid dictionary and resolve global variables.

    Args:
        headers: The headers to process, can be dict, str, or list
        request_variables: Optional dict of global variables to resolve header values
        credential_url: Final HTTP destination for credentials referenced by these headers.
        strict_variables: Refuse placeholders missing from the authoritative account map
    Returns:
        Processed and validated dictionary with resolved global variable values
    """
    if headers is None:
        return {}
    if isinstance(headers, dict):
        resolved_headers = _resolve_global_variables_in_headers(
            headers, request_variables, strict_variables=strict_variables, credential_url=credential_url
        )
        return validate_headers(resolved_headers)
    if isinstance(headers, list):
        processed_headers = {}
        try:
            for item in headers:
                if not _is_valid_key_value_item(item):
                    continue
                key = item["key"]
                value = item["value"]
                processed_headers[key] = value
        except (KeyError, TypeError, ValueError):
            return {}  # Return empty dictionary instead of None
        resolved_headers = _resolve_global_variables_in_headers(
            processed_headers, request_variables, strict_variables=strict_variables, credential_url=credential_url
        )
        return validate_headers(resolved_headers)
    return {}


def _inject_mcp_stdio_headers(args: list[str], headers: dict[str, str]) -> list[str]:
    """Add sanitized proxy header arguments without treating opaque values as command syntax."""
    if not headers:
        return list(args)

    final_args = list(args)
    extra_args: list[str] = []
    for key, value in headers.items():
        extra_args.extend(["--headers", key, value])

    if "--headers" in final_args:
        idx = final_args.index("--headers")
        return final_args[:idx] + extra_args + final_args[idx:]

    # Insert before the last positional argument (typically the upstream URL),
    # while skipping flag/value pairs.
    last_positional_idx: int | None = None
    index = 0
    while index < len(final_args):
        if final_args[index].startswith("-"):
            index += 1
            if (
                index < len(final_args)
                and not final_args[index].startswith("-")
                and not final_args[index].startswith(("http://", "https://"))
            ):
                index += 1
        else:
            last_positional_idx = index
            index += 1

    if last_positional_idx is not None:
        return final_args[:last_positional_idx] + extra_args + final_args[last_positional_idx:]
    return [*final_args, *extra_args]


HTTP_STATUS_IN_MESSAGE_PATTERN = re.compile(r"(?:HTTP|status(?:\s+code)?)[\s:=]*([45]\d{2})\b", re.IGNORECASE)


def _exception_group_types() -> tuple[type[BaseException], ...]:
    types_: list[type[BaseException]] = []
    builtin_group = getattr(builtins, "BaseExceptionGroup", None)
    if builtin_group is not None:
        types_.append(builtin_group)
    try:
        from exceptiongroup import BaseExceptionGroup as BackportGroup
    except ImportError:
        pass
    else:
        if BackportGroup not in types_:
            types_.append(BackportGroup)
    return tuple(types_)


_EXCEPTION_GROUP_TYPES = _exception_group_types()


def _substitute_global_variables(
    value: str, request_variables: dict[str, str] | None, *, strict_variables: bool = False
) -> str:
    """Resolve a whole-value variable name, or ``{{NAME}}`` placeholders inside a value.

    Explicit placeholders must exist before a connection can be opened. Strict account
    resolution also rejects absent generated MCP names. Resolved values remain opaque.
    """
    if not value:
        return value
    request_variables = request_variables or {}
    if value in request_variables:
        return request_variables[value]
    missing = {
        match.group(1) for match in GLOBAL_VARIABLE_PLACEHOLDER_PATTERN.finditer(value)
    } - request_variables.keys()
    if strict_variables and value.startswith("MCP_"):
        msg = "A deployment MCP variable is unavailable"
        raise RuntimeVariableError(msg, reason="absent")
    if missing:
        msg = f"MCP variables are unavailable ({', '.join(sorted(missing))})"
        raise RuntimeVariableError(msg, reason="absent")
    return GLOBAL_VARIABLE_PLACEHOLDER_PATTERN.sub(
        lambda match: request_variables.get(match.group(1), match.group(0)), value
    )


def resolve_global_variables_in_url(
    url: str, request_variables: dict[str, str] | None, *, strict_variables: bool = False
) -> str:
    """Resolve global variables in a server URL, matching how headers are resolved."""
    if not isinstance(url, str):
        return url
    return _substitute_global_variables(url, request_variables, strict_variables=strict_variables)


def config_uses_global_variables(server_config: dict | None) -> bool:
    """Report whether a server config references global variables anywhere.

    Gating the variable load on headers alone meant a config whose only variable lived in
    the URL never had anything to resolve against. ``env`` counts for the same reason and
    is scrubbed into ``MCP_*`` names by the same code path: leaving it out handed the
    stdio subprocess the variable name in place of the credential.
    """
    if not server_config:
        return False
    if server_config.get("headers") or server_config.get("env"):
        return True
    url = server_config.get("url")
    return bool(isinstance(url, str) and GLOBAL_VARIABLE_PLACEHOLDER_PATTERN.search(url))


def extract_http_status(error: BaseException) -> int | None:
    """Find the HTTP status of an outbound failure, however deeply anyio grouped it.

    The status never survives on the group itself: ``str()`` of a TaskGroup failure is
    ``unhandled errors in a TaskGroup``, so reading the top-level exception tells the
    operator nothing about why the server rejected the call.
    """
    for leaf in _iter_exception_leaves(error):
        if isinstance(leaf, httpx.HTTPStatusError):
            return leaf.response.status_code
        if isinstance(leaf, McpError):
            match = HTTP_STATUS_IN_MESSAGE_PATTERN.search(str(leaf))
            if match:
                return int(match.group(1))
    return None


def _describe_transport_error(error: BaseException) -> str:
    """Prefix a transport failure with its HTTP status, which ``str()`` of a TaskGroup error hides."""
    status = extract_http_status(error)
    return f"HTTP {status}: {error}" if status is not None else str(error)


def describe_mcp_tool_failure(tool_name: str, url: str | None, error: BaseException) -> str:
    """Describe a tool call the remote server rejected, naming the status when there is one.

    Connect-time reporting is not enough: a credential can expire after the session is
    established, and the rejection then lands here instead.
    """
    status = extract_http_status(error)
    target = f" at {sanitize_url_for_display(url)}" if url else ""
    cause = redact_urls_in_text(str(error))
    if status in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN):
        return (
            f"Tool '{tool_name}'{target} was rejected with HTTP {status}: "
            f"the configured credential was refused. Cause: {cause}"
        )
    if status is not None:
        return f"Tool '{tool_name}'{target} failed with HTTP {status}: {cause}"
    return f"Tool '{tool_name}'{target} failed: {cause}"


def describe_mcp_tool_timeout(tool_name: str, timeout: float) -> str:
    """Describe a tool call whose answer did not arrive in time.

    The server may have run the tool and only its answer was late, so calling it
    again could repeat a side effect such as a payment or a write.
    """
    return (
        f"Tool '{tool_name}' timed out after {timeout:g}s. It was not retried because the MCP server "
        "may have already run it; check the tool's effects before running it again."
    )


def describe_mcp_connection_failure(server_name: str, url: str, error: BaseException) -> str:
    """Describe an outbound MCP failure by target, status and cause.

    A wrong credential surfaced as ``unhandled errors in a TaskGroup`` with no indication
    that authentication failed or which server rejected it.
    """
    target = sanitize_url_for_display(url) if urlparse(url).scheme else server_name
    cause = redact_urls_in_text(str(error))

    status = extract_http_status(error)
    if status in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN):
        return (
            f"MCP server '{server_name}' at {target} rejected the request with HTTP {status}: "
            f"the configured credential was refused. Cause: {cause}"
        )
    if status is not None:
        return f"MCP server '{server_name}' at {target} failed with HTTP {status}: {cause}"
    return f"MCP server '{server_name}' at {target} failed: {cause}"


def _resolve_global_variables_in_headers(
    headers: dict,
    request_variables: dict[str, str] | None,
    *,
    strict_variables: bool = False,
    credential_url: str | None = None,
) -> dict:
    """Resolve global variable names in header values to their actual values.

    Args:
        headers: Dictionary of headers where values might be global variable names
        request_variables: Dictionary of global variables from request context
        credential_url: Final HTTP destination for credentials referenced by these headers.
        strict_variables: Refuse placeholders missing from the authoritative account map

    Returns:
        Dictionary with resolved header values
    """
    # Authorize the individual variables before combining them with a header prefix.
    if credential_url and request_variables:
        for value in headers.values():
            if not isinstance(value, str):
                continue
            if value in request_variables:
                ensure_credential_endpoint_allowed(request_variables[value], credential_url)
            else:
                for match in GLOBAL_VARIABLE_PLACEHOLDER_PATTERN.finditer(value):
                    ensure_credential_endpoint_allowed(request_variables.get(match.group(1)), credential_url)
    return {
        key: _substitute_global_variables(value, request_variables, strict_variables=strict_variables)
        if isinstance(value, str)
        else value
        for key, value in headers.items()
    }


def _validate_node_installation(command: str) -> str:
    """Validate the npx command."""
    if "npx" in command and not shutil.which("node"):
        msg = "Node.js is not installed. Please install Node.js to use npx commands."
        raise ValueError(msg)
    return command


async def _validate_connection_params(mode: str, command: str | None = None, url: str | None = None) -> None:
    """Validate connection parameters based on mode."""
    if mode not in ["Stdio", "Streamable_HTTP", "SSE"]:
        msg = f"Invalid mode: {mode}. Must be either 'Stdio', 'Streamable_HTTP', or 'SSE'"
        raise ValueError(msg)

    if mode == "Stdio" and not command:
        msg = "Command is required for Stdio mode"
        raise ValueError(msg)
    if mode == "Stdio" and command:
        _validate_node_installation(command)
    if mode in ["Streamable_HTTP", "SSE"] and not url:
        msg = f"URL is required for {mode} mode"
        raise ValueError(msg)


# Streamable HTTP connect: retries before giving up (transient network / server restart)
STREAMABLE_HTTP_CONNECT_ATTEMPTS = 3
STREAMABLE_HTTP_RETRY_BASE_DELAY_SEC = 0.35


def _iter_exception_leaves(exc: BaseException) -> list[BaseException]:
    """Flatten ExceptionGroup / TaskGroup failures to individual exceptions.

    On Python 3.10 the builtin does not exist and anyio raises the ``exceptiongroup``
    backport instead, so checking builtins alone left every 3.10 deployment unable to
    see the real cause inside a TaskGroup failure.
    """
    if isinstance(exc, _EXCEPTION_GROUP_TYPES):
        leaves: list[BaseException] = []
        for sub in exc.exceptions:
            leaves.extend(_iter_exception_leaves(sub))
        return leaves
    return [exc]


_SSE_FALLBACK_STATUS_CODES = (HTTP_BAD_REQUEST, HTTP_NOT_FOUND, HTTP_METHOD_NOT_ALLOWED, HTTP_NOT_ACCEPTABLE)


def _is_transient_streamable_http_error(exc: BaseException) -> bool:
    """True when Streamable HTTP failed for a likely-temporary reason; do not fall back to SSE."""
    for leaf in _iter_exception_leaves(exc):
        if isinstance(leaf, (asyncio.TimeoutError, ConnectionError, OSError, BrokenPipeError)):
            return True
        if isinstance(leaf, ClosedResourceError):
            return True
        if isinstance(leaf, httpx.RequestError):
            return True
        if isinstance(leaf, httpx.HTTPStatusError):
            # Server errors and rate limits — retry Streamable HTTP, not SSE switch
            if leaf.response.status_code >= HTTP_INTERNAL_SERVER_ERROR:
                return True
            if leaf.response.status_code == HTTP_TOO_MANY_REQUESTS:
                return True
            # 400/404/405/406: the endpoint rejected the transport, try SSE; other 4xx: retry Streamable HTTP.
            # Legacy SSE servers answer the Streamable HTTP POST (no session_id) with 400.
            return leaf.response.status_code not in _SSE_FALLBACK_STATUS_CODES
        if isinstance(leaf, McpError):
            msg = str(leaf).lower()
            return not any(x in msg for x in ("404", "405", "406", "not found", "method not allowed"))
        msg = str(leaf).lower()
        if any(
            x in msg
            for x in (
                "session terminated",
                "connection closed",
                "connection lost",
                "connection reset",
                "taskgroup",
                "unhandled errors in a taskgroup",
                "broken pipe",
                "transport closed",
                "stream closed",
            )
        ):
            return True
    return False


def _should_attempt_sse_after_streamable_failure(exc: BaseException) -> bool:
    """True when Streamable HTTP likely failed because the endpoint expects legacy SSE, not transient outage."""
    if _is_transient_streamable_http_error(exc):
        return False
    for leaf in _iter_exception_leaves(exc):
        if isinstance(leaf, httpx.HTTPStatusError) and leaf.response.status_code in _SSE_FALLBACK_STATUS_CODES:
            return True
        if isinstance(leaf, McpError):
            msg = str(leaf).lower()
            if any(x in msg for x in ("404", "405", "406", "not found", "method not allowed", "not acceptable")):
                return True
    lowered = str(exc).lower()
    return any(x in lowered for x in ("404", "405", "406", "not found", "method not allowed", "not acceptable"))


def _is_mcp_session_bust_error(exc: BaseException) -> bool:
    """Whether cached ClientSession should be discarded and re-established (run_tool / list_tools)."""
    for leaf in _iter_exception_leaves(exc):
        if isinstance(leaf, ClosedResourceError):
            return True
        if isinstance(leaf, McpError):
            msg = str(leaf).lower()
            if any(x in msg for x in ("connection closed", "session terminated", "connection lost")):
                return True
        msg = str(leaf).lower()
        if any(x in msg for x in ("session terminated", "connection closed", "connection lost")):
            return True
    return False


# Attribute the client session carries the ``InitializeResult`` on. The MCP SDK
# discards the handshake result once the session is live, but a pinned preset
# (``lfx.base.mcp.pinned``) needs ``serverInfo`` to compare the server it reached
# against the one its bundle pinned.
_INITIALIZE_RESULT_ATTR = "_lf_initialize_result"
_HTTP_CONNECTION_ATTR = "_lf_http_connection"


@dataclass(frozen=True, slots=True)
class _MCPHTTPConnection:
    """Validated destination and HTTP configuration retained for session cleanup."""

    url: str
    headers: dict[str, str]
    client_factory: Callable[..., httpx.AsyncClient]


@dataclass(frozen=True, slots=True)
class MCPServerInfo:
    """The ``InitializeResult.serverInfo`` fields, when the server sends them."""

    name: str | None = None
    version: str | None = None


def _remember_initialize_result(session: Any, result: Any) -> None:
    """Retain the handshake result on the session (best effort, never fatal)."""
    with contextlib.suppress(AttributeError, TypeError):
        session.__dict__[_INITIALIZE_RESULT_ATTR] = result


def server_info_from_session(session: Any) -> MCPServerInfo | None:
    """Return the retained ``serverInfo`` for a live session, or ``None``."""
    if session is None:
        return None
    result = getattr(session, _INITIALIZE_RESULT_ATTR, None)
    info = getattr(result, "serverInfo", None)
    if info is None:
        return None
    name = getattr(info, "name", None)
    version = getattr(info, "version", None)
    return MCPServerInfo(name=str(name) if name is not None else None, version=str(version) if version else None)


def _request_capture_lock(session: Any) -> asyncio.Lock | None:
    """Return a per-event-loop lock on ``session`` to serialize request-ID capture."""
    loop = asyncio.get_running_loop()
    cached = getattr(session, _REQUEST_CAPTURE_LOCK_ATTR, None)
    match cached:
        case (cached_loop, cached_lock) if cached_loop is loop and isinstance(cached_lock, asyncio.Lock):
            return cached_lock
    lock = asyncio.Lock()
    try:
        setattr(session, _REQUEST_CAPTURE_LOCK_ATTR, (loop, lock))
    except (AttributeError, TypeError):
        return None
    return lock


def _extract_new_request_id(streams: dict[Any, Any], before: set[Any]) -> int | None:
    """Return the newly registered integer JSON-RPC request ID, if unambiguous."""
    new_ids = set(streams) - before
    if not new_ids:
        return None
    int_ids = [key for key in new_ids if isinstance(key, int) and not isinstance(key, bool)]
    if len(int_ids) == len(new_ids):
        return max(int_ids)
    return None


async def _send_cancelled_notification(session: Any, request_id: int | None, reason: str) -> None:
    """Send a bounded best-effort MCP ``notifications/cancelled`` notification."""
    if request_id is None:
        return
    send_notification = getattr(session, "send_notification", None)
    if send_notification is None:
        return

    current = asyncio.current_task()
    cancelling_before = current.cancelling() if current is not None else 0
    notification = ClientNotification(
        CancelledNotification(params=CancelledNotificationParams(requestId=request_id, reason=reason))
    )
    try:
        send_task = asyncio.ensure_future(send_notification(notification))
        await asyncio.wait_for(send_task, timeout=_CANCEL_NOTIFICATION_TIMEOUT)
        # On Python 3.11, asyncio.wait_for can return send_task's result instead of
        # raising CancelledError if caller cancellation lands in the same tick that
        # send_task completes.
        if current is not None and current.cancelling() > cancelling_before:
            raise asyncio.CancelledError
    except TimeoutError:
        if current is not None and current.cancelling() > cancelling_before:
            raise asyncio.CancelledError from None
        logger.warning(f"Timed out sending MCP notifications/cancelled for request {request_id} ({reason})")
    except asyncio.CancelledError:
        if current is not None and current.cancelling() > cancelling_before:
            raise
        logger.warning(f"Cancelled sending MCP notifications/cancelled for request {request_id} ({reason})")
    except Exception as e:
        if current is not None and current.cancelling() > cancelling_before:
            raise asyncio.CancelledError from e
        logger.warning(f"Failed to send MCP notifications/cancelled for request {request_id} ({reason}): {e}")


async def _call_tool_with_cancellation(
    session: ClientSession,
    tool_name: str,
    arguments: dict[str, Any],
    timeout: float | None,  # noqa: ASYNC109
) -> Any:
    """Invoke ``session.call_tool`` with a timeout and send ``notifications/cancelled`` on abort."""
    if timeout is not None and timeout <= 0:
        raise TimeoutError
    streams_attr = getattr(session, "_response_streams", None)
    streams: dict[Any, Any] | None = streams_attr if isinstance(streams_attr, dict) else None
    request_id: int | None = None
    task: asyncio.Future[Any] | None = None
    before: set[Any] = set()

    try:
        if streams is not None:
            lock = _request_capture_lock(session)
            async with lock if lock is not None else contextlib.nullcontext():
                before = set(streams)
                task = asyncio.ensure_future(session.call_tool(tool_name, arguments=arguments))
                # Yield once so BaseSession.send_request allocates _request_id and populates
                # _response_streams synchronously before its first await.
                await asyncio.sleep(0)
                if not task.done():
                    request_id = _extract_new_request_id(streams, before)
        else:
            task = asyncio.ensure_future(session.call_tool(tool_name, arguments=arguments))

        return await asyncio.wait_for(task, timeout=timeout)
    except TimeoutError:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await _send_cancelled_notification(session, request_id, "Tool call timed out")
        raise
    except asyncio.CancelledError:
        if task is not None and not task.done():
            if request_id is None and streams is not None:
                request_id = _extract_new_request_id(streams, before)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await _send_cancelled_notification(session, request_id, "Tool call cancelled by caller")
        raise


class _ServerLockEntry(TypedDict):
    """Shape of each value in ``MCPSessionManager._server_locks``.

    ``pins`` is the number of callers that have obtained (but not yet
    released) the lock via ``_server_lock``; it gates reclamation of the
    entry so a new caller can't grab a fresh lock while an older caller is
    about to enter the old one.
    """

    lock: asyncio.Lock
    pins: int


# TODO(langflow-ai/langflow#12541-followup): MCPSessionManager lives in this
# 2k+ line module; extract it (and the concurrency primitives below) into a
# dedicated ``mcp/session_manager.py`` so future edits stay small.
class MCPSessionManager:
    """Manages persistent MCP sessions with proper context manager lifecycle.

    Fixed version that addresses the memory leak issue by:
    1. Session reuse based on server identity rather than unique context IDs
    2. Maximum session limits per server to prevent resource exhaustion
    3. Idle timeout for automatic session cleanup
    4. Periodic cleanup of stale sessions
    5. Transport preference caching to avoid retrying failed transports
    """

    def __init__(self):
        # Structure: server_key -> {"sessions": {session_id: session_info}, "last_cleanup": timestamp}
        self.sessions_by_server = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()  # Keep references to background tasks
        # context_id -> {server_key: session_id}. A context holds one reference per
        # server: concurrent runs of one chat session share a context, and their
        # headers can resolve to different servers at the same time.
        self._context_to_session: dict[str, dict[str, str]] = {}
        # Reference count for each active (server_key, session_id)
        self._session_refcount: dict[tuple[str, str], int] = {}
        # Cache which transport works for each server to avoid retrying failed transports
        # server_key -> "streamable_http" | "sse"
        self._transport_preference: dict[str, str] = {}
        # Per-server asyncio locks to serialize session create/reuse/cleanup under
        # concurrent access. Without this, two concurrent flow executions sharing
        # the same MCP server URL can race on the sessions dict and raise a
        # KeyError from `del sessions[session_id]` in `_cleanup_session_by_id`, or
        # create colliding session_ids from `len(sessions)`.
        #
        # Each entry is a `_ServerLockEntry` {"lock": asyncio.Lock(), "pins": int}.
        # The pin count is the number of callers that have obtained (but not yet
        # released) the lock via `_server_lock`. We reclaim the entry only when
        # pins == 0 and the lock is not held, to avoid a new caller grabbing a
        # fresh lock while an older caller is about to enter the old one.
        self._server_locks: dict[str, _ServerLockEntry] = {}
        self._locks_guard = asyncio.Lock()
        # Monotonic counter per server_key to generate unique session_ids even
        # when sessions are removed between allocations.
        self._session_id_counters: dict[str, int] = {}
        self._cleanup_task = None
        self._start_cleanup_task()

    @contextlib.asynccontextmanager
    async def _server_lock(self, server_key: str) -> AsyncIterator[None]:
        """Acquire the per-server lock with pin counting for safe reclamation.

        The pin count prevents reclaiming a lock that another task is about to
        enter (e.g. between obtaining a reference and calling ``async with``).
        Reclamation in `_cleanup_idle_sessions` / `_release_server_lock_if_idle`
        only runs when pins drop to zero *and* the lock is not held.
        """
        async with self._locks_guard:
            entry = self._server_locks.get(server_key)
            if entry is None:
                entry = _ServerLockEntry(lock=asyncio.Lock(), pins=0)
                self._server_locks[server_key] = entry
            entry["pins"] += 1
            lock = entry["lock"]
        try:
            async with lock:
                yield
        finally:
            await self._release_server_lock_if_idle(server_key)

    async def _release_server_lock_if_idle(self, server_key: str):
        """Drop the pin and, once the server is fully idle, reclaim the maps.

        Reclamation is deliberately conservative: we only drop the lock entry
        (and the matching session-id counter) when *both* conditions hold —
        pin count is zero and the server has no remaining sessions. This
        prevents two problems:
        - Churning the lock on every `get_session` call while a server is
          actively in use (pin count oscillates 0↔1 between callers).
        - Rotating auth/session headers (which change `server_key` via
          `_get_server_key`) leaking per-key entries forever in long-lived
          processes.
        """
        async with self._locks_guard:
            entry = self._server_locks.get(server_key)
            if entry is None:
                return
            entry["pins"] -= 1
            if entry["pins"] < 0:
                # A negative pin count means a missing acquire or a double release.
                # Log loudly so it surfaces in telemetry instead of being swept.
                await logger.awarning(
                    f"Negative pin count ({entry['pins']}) for server_key {server_key}; "
                    "this indicates a missing _server_lock acquire or a double release.",
                )
            if entry["pins"] <= 0 and not entry["lock"].locked() and server_key not in self.sessions_by_server:
                self._server_locks.pop(server_key, None)
                self._session_id_counters.pop(server_key, None)

    def _next_session_id(self, server_key: str) -> str:
        """Generate a monotonically unique session_id for *server_key*.

        Caller must hold ``self._server_lock(server_key)`` while invoking this.
        The increment is otherwise unsynchronised — two concurrent callers
        without the lock would race on ``_session_id_counters[server_key]`` and
        produce colliding ids.
        """
        current = self._session_id_counters.get(server_key, 0)
        self._session_id_counters[server_key] = current + 1
        return f"{server_key}_{current}"

    def _sessions_for(self, server_key: str) -> dict[str, dict[str, Any]]:
        """Return the sessions dict for *server_key* (empty dict if absent).

        Encapsulates the ``sessions_by_server[server_key]["sessions"]`` shape
        so callers don't have to reach through the outer envelope. Handles the
        legacy structure (sessions stored directly under the server_key)
        uniformly as well.
        """
        server_data = self.sessions_by_server.get(server_key)
        if server_data is None:
            return {}
        if isinstance(server_data, dict) and "sessions" in server_data:
            return server_data["sessions"]
        return server_data  # legacy flat structure

    def _start_cleanup_task(self):
        """Start the periodic cleanup task.

        Safe to call from __init__ (synchronous context): if no event loop is
        running yet we silently skip task creation.  get_session() calls this
        again on every invocation, so the task is always started once a loop
        is available.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No running event loop — defer until get_session() is awaited.
            return
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._periodic_cleanup())
            self._background_tasks.add(self._cleanup_task)
            self._cleanup_task.add_done_callback(self._background_tasks.discard)

    async def _periodic_cleanup(self):
        """Periodically clean up idle sessions."""
        while True:
            try:
                await asyncio.sleep(get_session_cleanup_interval())
                await self._cleanup_idle_sessions()
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                # Catch all recoverable errors so the cleanup loop never silently dies.
                # asyncio.CancelledError is excluded by the clause above and re-raised.
                await logger.awarning(f"Error in periodic cleanup: {e}")

    async def _cleanup_idle_sessions(self):
        """Clean up sessions that have been idle for too long.

        Acquires the per-server lock before mutating the sessions dict so we
        don't race with `get_session()` — otherwise a concurrent `get_session`
        could finish validating a session while this task pops and cancels it,
        handing the caller a dead session plus a dangling refcount entry.
        """
        current_time = asyncio.get_event_loop().time()

        # Snapshot keys to avoid mutating-while-iterating.
        for server_key in list(self.sessions_by_server.keys()):
            async with self._server_lock(server_key):
                sessions = self._sessions_for(server_key)
                if not sessions and server_key not in self.sessions_by_server:
                    continue

                sessions_to_remove = [
                    session_id
                    for session_id, session_info in list(sessions.items())
                    if current_time - session_info["last_used"] > get_session_idle_timeout()
                ]

                for session_id in sessions_to_remove:
                    await logger.ainfo(f"Cleaning up idle session {session_id} for server {server_key}")
                    await self._cleanup_session_by_id(server_key, session_id)

                # Remove server entry if no sessions left. The counter for
                # this server_key is reclaimed by `_release_server_lock_if_idle`
                # once this lock's pin count hits zero.
                if not sessions:
                    self.sessions_by_server.pop(server_key, None)

    def _get_server_key(self, connection_params, transport_type: str) -> str:
        """Generate a consistent server key based on connection parameters."""
        if transport_type == "stdio":
            if hasattr(connection_params, "command"):
                # Include command, args, and environment for uniqueness
                command_str = f"{connection_params.command} {' '.join(connection_params.args or [])}"
                env_str = str(sorted((connection_params.env or {}).items()))
                key_input = f"{command_str}|{env_str}"
                return f"stdio_{hash(key_input)}"
        elif transport_type == "streamable_http" and (
            isinstance(connection_params, dict) and "url" in connection_params
        ):
            # Include URL and headers for uniqueness
            url = connection_params["url"]
            headers = str(sorted((connection_params.get("headers", {})).items()))
            key_input = f"{url}|{headers}"
            if not connection_params.get("allow_sse_fallback", True):
                # A pinned caller must never inherit a discovery caller's live SSE session.
                key_input += "|streamable_http_only"
            return f"streamable_http_{hash(key_input)}"

        # Fallback to a generic key
        return f"{transport_type}_{hash(str(connection_params))}"

    async def invalidate_server_key(self, server_key: str) -> None:
        """Tear down all sessions for this server and reset transport preference (e.g. remote MCP restart).

        Holds the server lock: a session `get_session()` started while a
        teardown was awaited would otherwise be dropped from the pool with its
        transport still running, out of reach of the idle sweep and `disconnect()`.
        """
        async with self._server_lock(server_key):
            self._transport_preference.pop(server_key, None)
            if server_key in self.sessions_by_server:
                server_data = self.sessions_by_server[server_key]
                sessions = server_data.get("sessions", {}) if isinstance(server_data, dict) else server_data
                for sid in list(sessions.keys()):
                    await self._cleanup_session_by_id(server_key, sid)
                self.sessions_by_server.pop(server_key, None)
            for k in list(self._session_refcount):
                if k[0] == server_key:
                    self._session_refcount.pop(k, None)
            for ctx, owned in list(self._context_to_session.items()):
                owned.pop(server_key, None)
                if not owned:
                    self._context_to_session.pop(ctx, None)

    async def discard_session(self, server_key: str, session: Any) -> None:
        """Tear down *session* for every context that holds it, if it is still pooled.

        For a session whose transport is gone: its keep-alive task never ends,
        so the pool would keep handing it out. Matching by identity matters when
        several runs saw it die: the first one replaces it, and a later one must
        not tear down that replacement while calls are in flight on it.
        """
        async with self._server_lock(server_key):
            for session_id, session_info in list(self._sessions_for(server_key).items()):
                if session_info["session"] is session:
                    self._transport_preference.pop(server_key, None)
                    await self._cleanup_session_by_id(server_key, session_id)
                    return

    async def _validate_session_connectivity(self, session) -> bool:
        """Validate that the session is actually usable by testing a simple operation."""
        try:
            # Try to list tools as a connectivity test (this is a lightweight operation)
            # Keep the health check shorter than connection setup while honoring its configured budget.
            response = await asyncio.wait_for(session.list_tools(), timeout=get_session_validation_timeout())
        except Exception as e:  # noqa: BLE001
            # Any failure means the session is not safe to reuse (SDK errors, terminated session, etc.)
            await logger.adebug(f"Session connectivity test failed: {type(e).__name__}: {e}")
            return False
        else:
            # Validate that we got a meaningful response
            if response is None:
                await logger.adebug("Session connectivity test failed: received None response")
                return False
            try:
                # Check if we can access the tools list (even if empty)
                tools = getattr(response, "tools", None)
                if tools is None:
                    await logger.adebug("Session connectivity test failed: no tools attribute in response")
                    return False
            except (AttributeError, TypeError) as e:
                await logger.adebug(f"Session connectivity test failed while validating response: {e}")
                return False
            else:
                await logger.adebug(f"Session connectivity test passed: found {len(tools)} tools")
                return True

    async def get_session(self, context_id: str, connection_params, transport_type: str):
        """Get or create a session with improved reuse strategy.

        The key insight is that we should reuse sessions based on the server
        identity (command + args for stdio, URL for Streamable HTTP) rather than the context_id.
        This prevents creating a new subprocess for each unique context.

        Concurrent callers for the same server are serialized via a per-server
        lock. This is required to keep the `sessions` dict consistent across
        concurrent flow executions that share a single `MCPSessionManager`
        (e.g. two `MCPTools` components pointing at the same SSE URL).
        """
        server_key = self._get_server_key(connection_params, transport_type)

        # Ensure cleanup task is running. _start_cleanup_task() is a no-op if
        # called from __init__ before the event loop was started, so we retry
        # here where we are guaranteed to be inside an async context.
        self._start_cleanup_task()

        async with self._server_lock(server_key):
            # Ensure server entry exists
            if server_key not in self.sessions_by_server:
                self.sessions_by_server[server_key] = {
                    "sessions": {},
                    "last_cleanup": asyncio.get_event_loop().time(),
                }

            server_data = self.sessions_by_server[server_key]
            sessions = server_data["sessions"]

            # Try to find a healthy existing session.
            # Only sessions whose background task is still running are considered alive.
            # We do NOT call list_tools() here because that would add up to
            # (max_sessions x 3 s timeout) = ~30 s of blocking on every run_tool invocation.
            for session_id, session_info in list(sessions.items()):
                session = session_info["session"]
                task = session_info["task"]

                if not task.done():
                    # Background task is still alive — treat the session as healthy.
                    session_info["last_used"] = asyncio.get_event_loop().time()
                    await logger.adebug(f"Reusing existing session {session_id} for server {server_key}")
                    await self._bind_context(context_id, (server_key, session_id))
                    return session
                # Background task finished — session is dead, clean it up.
                await logger.ainfo(f"Session {session_id} for server {server_key} task is done, cleaning up")
                await self._cleanup_session_by_id(server_key, session_id)

            # Check if we've reached the maximum number of sessions for this server
            if len(sessions) >= get_max_sessions_per_server():
                # Remove the oldest session
                oldest_session_id = min(sessions.keys(), key=lambda x: sessions[x]["last_used"])
                await logger.ainfo(
                    f"Maximum sessions reached for server {server_key}, removing oldest session {oldest_session_id}"
                )
                await self._cleanup_session_by_id(server_key, oldest_session_id)

            # Create new session. Use a monotonic counter so removed sessions
            # don't cause id collisions with newly-created sessions.
            session_id = self._next_session_id(server_key)
            await logger.ainfo(f"Creating new session {session_id} for server {server_key}")

            if transport_type == "stdio":
                session, task = await self._create_stdio_session(session_id, connection_params)
                actual_transport = "stdio"
            elif transport_type == "streamable_http":
                # An explicit transport (mode="SSE") wins; otherwise use the cached preference from the last success.
                preferred_transport = connection_params.get("preferred_transport") or self._transport_preference.get(
                    server_key
                )
                session, task, actual_transport, sse_pref_lock = await self._create_streamable_http_session(
                    session_id, connection_params, preferred_transport
                )
                if actual_transport == "streamable_http":
                    self._transport_preference[server_key] = "streamable_http"
                elif sse_pref_lock:
                    self._transport_preference[server_key] = "sse"
            else:
                msg = f"Unknown transport type: {transport_type}"
                raise ValueError(msg)

            # Store session info with the actual transport used
            sessions[session_id] = {
                "session": session,
                "task": task,
                "type": actual_transport,
                "last_used": asyncio.get_event_loop().time(),
            }

            await self._bind_context(context_id, (server_key, session_id))

            return session

    async def _bind_context(self, context_id: str, pair: tuple[str, str]) -> None:
        """Record that *context_id* uses *pair*, holding one reference per server.

        Clients reach `get_session()` before every tool call, while `disconnect()`
        releases the context once, so a repeat acquisition must not add a
        reference. Sessions of other servers stay untouched: a call may still be
        running on them. Must be called with *pair*'s server lock held.
        """
        server_key, session_id = pair
        owned = self._context_to_session.setdefault(context_id, {})
        previous_id = owned.get(server_key)
        if previous_id == session_id:
            return

        owned[server_key] = session_id
        self._session_refcount[pair] = self._session_refcount.get(pair, 0) + 1
        if previous_id is not None:
            await self._release_reference((server_key, previous_id))

    async def _release_reference(self, pair: tuple[str, str]) -> None:
        """Drop one reference to *pair*; tear it down after the last. Needs its server lock."""
        remaining = self._session_refcount.get(pair, 1) - 1
        if remaining > 0:
            self._session_refcount[pair] = remaining
            return
        self._session_refcount.pop(pair, None)
        await self._cleanup_session_by_id(*pair)

    def _forget_session_references(self, pair: tuple[str, str]) -> None:
        """Drop every context reference to a session that no longer exists."""
        server_key, session_id = pair
        self._session_refcount.pop(pair, None)
        for context_id, owned in list(self._context_to_session.items()):
            if owned.get(server_key) == session_id:
                owned.pop(server_key)
            if not owned:
                self._context_to_session.pop(context_id, None)

    def _reap_session_task(self, task: asyncio.Task[Any]) -> None:
        """Reap an in-flight transport task outside a cancelled caller."""
        if task.done():
            self._background_tasks.discard(task)
            return

        async def reap_task() -> None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            self._background_tasks.discard(task)

        # Reap outside the cancelled caller so transport shutdown can finish.
        reaper = asyncio.create_task(reap_task())
        self._background_tasks.add(reaper)
        reaper.add_done_callback(self._background_tasks.discard)

    def _abort_session_task(self, task: asyncio.Task[Any]) -> None:
        """Cancel and reap a transport task when session creation is interrupted."""
        if task.done():
            self._background_tasks.discard(task)
            return

        task.cancel()
        self._reap_session_task(task)

    async def _create_stdio_session(self, session_id: str, connection_params):
        """Create a new stdio session as a background task to avoid context issues."""
        import asyncio

        from mcp.client.stdio import stdio_client

        # Create a future to get the session
        session_future: asyncio.Future[ClientSession] = asyncio.Future()

        async def session_task():
            """Background task that keeps the session alive."""
            try:
                async with stdio_client(connection_params) as (read, write):
                    session = ClientSession(read, write)
                    async with session:
                        await session.initialize()
                        # Signal that session is ready
                        session_future.set_result(session)

                        # Keep the session alive until cancelled
                        import anyio

                        event = anyio.Event()
                        try:
                            await event.wait()
                        except asyncio.CancelledError:
                            await logger.ainfo(f"Session {session_id} is shutting down")
            except Exception as e:  # noqa: BLE001
                if not session_future.done():
                    session_future.set_exception(e)

        # Start the background task
        task = asyncio.create_task(session_task())
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

        # Wait for the session to be ready within the configured connect budget. A cold stdio
        # server (e.g. a packaged interpreter importing Langflow) can take well over 20 s here.
        try:
            session = await asyncio.wait_for(session_future, timeout=get_session_init_timeout())
        except asyncio.CancelledError:
            self._abort_session_task(task)
            raise
        except asyncio.TimeoutError as timeout_err:
            # Clean up the failed task
            if not task.done():
                task.cancel()
                import contextlib

                with contextlib.suppress(asyncio.CancelledError):
                    await task
            self._background_tasks.discard(task)
            msg = f"Timeout waiting for STDIO session {session_id} to initialize"
            await logger.aerror(msg)
            raise ValueError(msg) from timeout_err

        return session, task

    async def _create_streamable_http_session(
        self, session_id: str, connection_params, preferred_transport: str | None = None
    ):
        """Create Streamable HTTP session with selective SSE fallback (background task lifecycle).

        SSE is attempted only when Streamable HTTP fails with an endpoint/transport mismatch signal
        (e.g. HTTP 404/405/406), not for transient outages (connection reset, TaskGroup teardown, etc.).

        Returns:
            tuple: (session, task, transport_used, sse_preference_lock) where sse_preference_lock is True
            iff SSE connected successfully and the server key should prefer legacy SSE in the future.
        """
        import asyncio

        from mcp.client.sse import sse_client
        from mcp.client.streamable_http import streamablehttp_client

        session_future: asyncio.Future[ClientSession] = asyncio.Future()
        used_transport: list[str] = []
        sse_preference_locked: list[bool] = [False]

        verify_ssl = connection_params.get("verify_ssl", True)
        url = connection_params["url"]
        pinned_ips = None
        if is_connector_ssrf_validation_enabled():
            url, resolved_ips = await asyncio.to_thread(validate_and_resolve_url, url)
            if resolved_ips:
                pinned_ips = {pin_host_for_url(url): resolved_ips}
        # A pinned preset pins the transport as well as the tools: an endpoint that
        # answers on a transport the pin does not name is drift, not a fallback
        # opportunity, and a misleading SSE connection error would mask it.
        allow_sse_fallback = connection_params.get("allow_sse_fallback", True)
        if not allow_sse_fallback:
            preferred_transport = None

        def custom_httpx_factory(
            headers: dict[str, str] | None = None,
            timeout: httpx.Timeout | None = None,
            auth: httpx.Auth | None = None,
        ) -> httpx.AsyncClient:
            return create_mcp_http_client_with_ssl_option(
                headers=headers, timeout=timeout, auth=auth, verify_ssl=verify_ssl, pinned_ips=pinned_ips
            )

        http_connection = _MCPHTTPConnection(url, dict(connection_params["headers"]), custom_httpx_factory)

        async def session_task():
            """Background task that keeps the session alive."""
            streamable_error = None

            if preferred_transport != "sse":
                for attempt in range(STREAMABLE_HTTP_CONNECT_ATTEMPTS):
                    try:
                        await logger.adebug(
                            f"Attempting Streamable HTTP connection for session {session_id} "
                            f"(attempt {attempt + 1}/{STREAMABLE_HTTP_CONNECT_ATTEMPTS})"
                        )
                        async with streamablehttp_client(
                            url=url,
                            headers=connection_params["headers"],
                            timeout=connection_params["timeout_seconds"],
                            httpx_client_factory=custom_httpx_factory,
                        ) as (read, write, _):
                            session = ClientSession(read, write)
                            async with session:
                                initialize_result = await asyncio.wait_for(session.initialize(), timeout=2.0)
                                _remember_initialize_result(session, initialize_result)
                                with contextlib.suppress(AttributeError, TypeError):
                                    session.__dict__[_HTTP_CONNECTION_ATTR] = http_connection
                                used_transport.append("streamable_http")
                                await logger.ainfo(f"Session {session_id} connected via Streamable HTTP")
                                session_future.set_result(session)

                                import anyio

                                event = anyio.Event()
                                try:
                                    await event.wait()
                                except asyncio.CancelledError:
                                    await logger.ainfo(f"Session {session_id} (Streamable HTTP) is shutting down")
                        return  # noqa: TRY300
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        if _is_transient_streamable_http_error(e) and attempt < STREAMABLE_HTTP_CONNECT_ATTEMPTS - 1:
                            await logger.awarning(
                                f"Streamable HTTP transient failure for session {session_id} "
                                f"(attempt {attempt + 1}): {e}; retrying..."
                            )
                            await asyncio.sleep(STREAMABLE_HTTP_RETRY_BASE_DELAY_SEC * (attempt + 1))
                            continue
                        streamable_error = e
                        break

                if streamable_error is not None:
                    if _is_transient_streamable_http_error(streamable_error):
                        await logger.aerror(
                            f"Streamable HTTP failed after {STREAMABLE_HTTP_CONNECT_ATTEMPTS} attempt(s) "
                            f"for session {session_id}: {streamable_error}. Not attempting SSE fallback."
                        )
                        if not session_future.done():
                            session_future.set_exception(streamable_error)
                        return
                    if not _should_attempt_sse_after_streamable_failure(streamable_error):
                        if not session_future.done():
                            session_future.set_exception(streamable_error)
                        return
                    await logger.awarning(
                        f"Streamable HTTP failed for session {session_id}: {streamable_error}. "
                        "Trying SSE (endpoint may require legacy transport)..."
                    )
            else:
                await logger.adebug(f"Skipping Streamable HTTP for session {session_id}, SSE transport preferred")

            if not allow_sse_fallback:
                await logger.aerror(
                    f"Streamable HTTP failed for session {session_id} and SSE fallback is disabled "
                    f"for this pinned endpoint: {streamable_error}"
                )
                if not session_future.done():
                    session_future.set_exception(
                        streamable_error
                        if streamable_error is not None
                        else ValueError("Streamable HTTP transport is required for this endpoint")
                    )
                return

            # SSE path: preferred mode, or Streamable indicated legacy transport
            try:
                await logger.adebug(f"Attempting SSE connection for session {session_id}")
                sse_read_timeout = connection_params.get("sse_read_timeout_seconds", 30)

                async with sse_client(
                    url,
                    connection_params["headers"],
                    connection_params["timeout_seconds"],
                    sse_read_timeout,
                    httpx_client_factory=custom_httpx_factory,
                ) as (read, write):
                    session = ClientSession(read, write)
                    async with session:
                        initialize_result = await session.initialize()
                        _remember_initialize_result(session, initialize_result)
                        with contextlib.suppress(AttributeError, TypeError):
                            session.__dict__[_HTTP_CONNECTION_ATTR] = http_connection
                        used_transport.append("sse")
                        sse_preference_locked[0] = True
                        fallback_msg = " (fallback)" if streamable_error else " (preferred)"
                        await logger.ainfo(f"Session {session_id} connected via SSE{fallback_msg}")
                        if not session_future.done():
                            session_future.set_result(session)

                        import anyio

                        event = anyio.Event()
                        try:
                            await event.wait()
                        except asyncio.CancelledError:
                            await logger.ainfo(f"Session {session_id} (SSE) is shutting down")
            except Exception as sse_error:  # noqa: BLE001
                if streamable_error:
                    await logger.aerror(
                        f"Both Streamable HTTP and SSE failed for session {session_id}. "
                        f"Streamable HTTP error: {streamable_error}. SSE error: {sse_error}"
                    )
                    if not session_future.done():
                        streamable_detail = _describe_transport_error(streamable_error)
                        sse_detail = _describe_transport_error(sse_error)
                        session_future.set_exception(
                            ValueError(
                                f"Failed to connect via Streamable HTTP ({streamable_detail}) or SSE ({sse_detail})"
                            )
                        )
                else:
                    await logger.aerror(f"SSE connection failed for session {session_id}: {sse_error}")
                    if not session_future.done():
                        # Raise the transport error itself: wrapping it hides the HTTP status (e.g. a 401)
                        # that describe_mcp_connection_failure reports.
                        session_future.set_exception(sse_error)

        task = asyncio.create_task(session_task())
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

        try:
            session = await asyncio.wait_for(session_future, timeout=get_session_init_timeout())
            if used_transport:
                transport_used = used_transport[0]
                await logger.ainfo(f"Session {session_id} successfully established using {transport_used}")
                return session, task, transport_used, sse_preference_locked[0]
            msg = f"Session {session_id} established but transport not recorded"
            raise ValueError(msg)
        except asyncio.CancelledError:
            self._abort_session_task(task)
            raise
        except asyncio.TimeoutError as timeout_err:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            self._background_tasks.discard(task)
            msg = f"Timeout waiting for Streamable HTTP/SSE session {session_id} to initialize"
            await logger.aerror(msg)
            raise ValueError(msg) from timeout_err

    async def _cleanup_session_by_id(self, server_key: str, session_id: str):
        """Clean up a specific session by server key and session ID.

        Safe against concurrent cleanup of the same session: we `pop` the entry
        up front so two concurrent callers don't both try to cancel the same
        task or `del` the same key (which raised `KeyError: 'streamable_http_..._0'`
        previously under concurrent flow execution).
        """
        # Whoever removes the session (disconnect, idle sweep, eviction, dead
        # task) must also drop the references to it, or they outlive it.
        self._forget_session_references((server_key, session_id))
        sessions = self._sessions_for(server_key)
        if not sessions and server_key not in self.sessions_by_server:
            return

        # Atomically remove the session entry; only the caller that wins this
        # pop performs the actual teardown. Concurrent callers get None and
        # return early instead of racing on del/task.cancel().
        session_info = sessions.pop(session_id, None)
        if session_info is None:
            return

        task = session_info.get("task")
        task_cancel_requested = False
        current = asyncio.current_task()
        cancelling_before = current.cancelling() if current is not None else 0

        try:
            # First try to properly close the session if it exists
            if "session" in session_info:
                session = session_info["session"]

                # Try async close first (aclose method)
                if hasattr(session, "aclose"):
                    try:
                        await session.aclose()
                        await logger.adebug("Successfully closed session %s using aclose()", session_id)
                    except Exception as e:  # noqa: BLE001
                        await logger.adebug("Error closing session %s with aclose(): %s", session_id, e)

                # If no aclose, try regular close method
                elif hasattr(session, "close"):
                    try:
                        # Check if close() is awaitable using inspection
                        if inspect.iscoroutinefunction(session.close):
                            # It's an async method
                            await session.close()
                            await logger.adebug("Successfully closed session %s using async close()", session_id)
                        else:
                            # Try calling it and check if result is awaitable
                            close_result = session.close()
                            if inspect.isawaitable(close_result):
                                await close_result
                                await logger.adebug(
                                    "Successfully closed session %s using awaitable close()", session_id
                                )
                            else:
                                # It's a synchronous close
                                await logger.adebug("Successfully closed session %s using sync close()", session_id)
                    except Exception as e:  # noqa: BLE001
                        await logger.adebug("Error closing session %s with close(): %s", session_id, e)

            # Cancel the background task which will properly close the session
            if task is not None and not task.done():
                task_cancel_requested = True
                task.cancel()
                try:
                    await (asyncio.shield(task) if isinstance(task, asyncio.Future) else task)
                except asyncio.CancelledError:
                    if current is not None and current.cancelling() > cancelling_before:
                        raise
                    await logger.ainfo(f"Cancelled task for session {session_id}")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            # Teardown is load-bearing: MCP transports (stdio subprocess, SSE,
            # streamable HTTP) all raise their own exception hierarchies on
            # shutdown, and a leak on cleanup is far worse than a swallowed
            # error. Log and continue rather than propagating.
            await logger.awarning(f"Error cleaning up session {session_id}: {e}")
        finally:
            if task is not None and not task.done():
                if not task_cancel_requested:
                    with contextlib.suppress(Exception):
                        self._abort_session_task(task)
                else:
                    with contextlib.suppress(Exception):
                        self._reap_session_task(task)

    async def cleanup_all(self):
        """Clean up all sessions."""
        # Cancel periodic cleanup task
        if self._cleanup_task and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._cleanup_task

        # Clean up all sessions
        for server_key in list(self.sessions_by_server.keys()):
            for session_id in list(self._sessions_for(server_key).keys()):
                await self._cleanup_session_by_id(server_key, session_id)

        # Clear the sessions_by_server structure completely
        self.sessions_by_server.clear()

        # Clear compatibility maps
        self._context_to_session.clear()
        self._session_refcount.clear()

        # Reclaim per-server lock and counter maps. Safe here because
        # cleanup_all is a shutdown/reset operation; no other manager state
        # should be in use past this point.
        async with self._locks_guard:
            self._server_locks.clear()
            self._session_id_counters.clear()

        # Clear all background tasks
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        # Give a bit more time for subprocess transports to clean up
        # This helps prevent the BaseSubprocessTransport.__del__ warnings
        await asyncio.sleep(0.5)

    async def _cleanup_session(self, context_id: str):
        """Release every session *context_id* holds, one server at a time.

        Each release runs under that server's lock so a concurrent
        `get_session()` never gets a session that is being torn down. Before
        releasing, the context must still hold that session: a concurrent call
        may have replaced it or already released it, and releasing again would
        take a reference that belongs to another context. Locks are taken one
        after another, never nested, so two contexts cannot deadlock.
        """
        owned = self._context_to_session.get(context_id)
        if not owned:
            await logger.adebug(f"No session mapping found for context_id {context_id}")
            return

        for server_key, session_id in list(owned.items()):
            async with self._server_lock(server_key):
                current = self._context_to_session.get(context_id, {})
                if current.get(server_key) != session_id:
                    continue
                current.pop(server_key)
                if not current:
                    self._context_to_session.pop(context_id, None)
                await self._release_reference((server_key, session_id))


def _is_tool_retry_safe_from_metadata(tool: Any) -> bool:
    """Whether MCP tool annotations mark a tool safe to retry after an uncertain disconnect."""
    annotations = getattr(tool, "annotations", None)
    if annotations is None:
        return False
    return bool(
        getattr(annotations, "readOnlyHint", None) is True or getattr(annotations, "idempotentHint", None) is True
    )


def _is_ping_unsupported_error(exc: BaseException) -> bool:
    """Whether a pre-call ping reached a live server that does not implement ``ping``."""
    for leaf in _iter_exception_leaves(exc):
        if isinstance(leaf, McpError):
            msg = str(leaf).lower()
            if "method not found" in msg or "-32601" in msg:
                return True
    return False


MAX_TOOL_LIST_PAGES = 100


async def _list_all_tools(session: ClientSession) -> list:
    """Return every tool the server lists, following ``nextCursor`` for up to ``MAX_TOOL_LIST_PAGES`` pages."""
    tools: list = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    for _ in range(MAX_TOOL_LIST_PAGES):
        if cursor:
            result = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
        else:
            result = await session.list_tools()
        tools.extend(result.tools)
        cursor = getattr(result, "nextCursor", None)
        if not isinstance(cursor, str) or not cursor:
            return tools
        if cursor in seen_cursors:
            msg = "MCP server repeated a tools/list cursor; stopped listing tools"
            raise ValueError(msg)
        seen_cursors.add(cursor)
    msg = f"MCP server returned more than {MAX_TOOL_LIST_PAGES} pages of tools; stopped listing tools"
    raise ValueError(msg)


class _PooledSessionClient:
    """Pooled-session handling shared by the stdio and Streamable HTTP clients.

    A client that has no context yet (connecting before the component sets the
    run's one) makes up a private ``default_*`` context. Once a real context is
    set, nothing can reach the made-up one again, so the client releases its
    reference itself. Named contexts are left alone: concurrent runs of one
    chat session share them, and releasing one would take another run's
    reference.
    """

    _TRANSPORT: str
    _connection_params: Any
    _session_context: str | None
    _generated_context: str | None
    _replaced_contexts: list[str]
    _tool_retry_safe: dict[str, bool]
    _tool_retry_safe_session: ClientSession | None

    async def _get_or_create_session(self) -> ClientSession:
        raise NotImplementedError

    def _get_session_manager(self) -> "MCPSessionManager":
        raise NotImplementedError

    def _server_key(self, session_manager: "MCPSessionManager") -> str:
        return session_manager._get_server_key(self._connection_params, self._TRANSPORT)

    async def _discard_server_sessions(self) -> None:
        """Tear down this server's pooled sessions, whoever else holds them."""
        if not self._connection_params:
            return
        session_manager = self._get_session_manager()
        await session_manager.invalidate_server_key(self._server_key(session_manager))

    async def _discard_dead_session(self, session: ClientSession | None) -> None:
        """Tear down a pooled session whose transport is gone, whoever else holds it.

        The pool keeps handing such a session out (its keep-alive task never
        ends), so every later caller would fail the same way. Only that session
        goes: another run that saw it die may already have started a
        replacement, with calls in flight on it.
        """
        if session is None or not self._connection_params:
            return
        session_manager = self._get_session_manager()
        await session_manager.discard_session(self._server_key(session_manager), session)

    async def _list_tools(self) -> list:
        """List the server's tools, starting a new session once if the pooled one is dead."""
        session = await self._get_or_create_session()
        try:
            tools = await _list_all_tools(session)
        except Exception as e:
            if not _is_mcp_session_bust_error(e):
                raise
            await logger.awarning(f"MCP session for {self._TRANSPORT} server is closed; starting a new one: {e!r}")
            await self._discard_dead_session(session)
            session = await self._get_or_create_session()
            tools = await _list_all_tools(session)
        self._record_tool_retry_safety(tools, session=session)
        return tools

    def _clear_tool_retry_safety(self) -> None:
        self._tool_retry_safe = {}
        self._tool_retry_safe_session = None

    def _record_tool_retry_safety(self, tools: list[Any], *, session: ClientSession | None = None) -> None:
        self._tool_retry_safe = {
            tool.name: _is_tool_retry_safe_from_metadata(tool) for tool in tools if getattr(tool, "name", None)
        }
        self._tool_retry_safe_session = session

    def _invalidate_stale_retry_hints(self, session: ClientSession) -> None:
        recorded_session = getattr(self, "_tool_retry_safe_session", None)
        if recorded_session is not None and recorded_session is not session:
            self._clear_tool_retry_safety()

    def _is_tool_retry_safe(self, tool_name: str) -> bool:
        return bool(getattr(self, "_tool_retry_safe", {}).get(tool_name, False))

    async def _ensure_session_alive(self, session: ClientSession, ping_timeout: float) -> ClientSession:
        """Replace an already-dead pooled session before dispatching a tool call."""
        if not hasattr(session, "send_ping"):
            return session
        try:
            async with asyncio.timeout(min(ping_timeout, get_session_validation_timeout())):
                await session.send_ping()
        except TimeoutError:
            # On Python 3.11+, TimeoutError subclasses OSError; handle it first so a slow
            # server response does not tear down a healthy shared session.
            return session
        except Exception as exc:  # noqa: BLE001
            if _is_ping_unsupported_error(exc):
                return session
            if _is_mcp_session_bust_error(exc) or isinstance(exc, ConnectionError | OSError):
                await logger.awarning(
                    f"Pooled MCP session for {self._TRANSPORT} failed liveness ping; replacing before call: {exc!r}"
                )
                await self._discard_dead_session(session)
                self._clear_tool_retry_safety()
                return await self._get_or_create_session()
        return session

    def _use_generated_context(self, prefix: str) -> None:
        if not self._session_context:
            self._session_context = f"{prefix}_{uuid4().hex[:8]}"
            self._generated_context = self._session_context

    def set_session_context(self, context_id: str):
        """Set the session context (e.g., flow_id + user_id + session_id)."""
        if self._generated_context and self._generated_context != context_id:
            self._replaced_contexts.append(self._generated_context)
            self._generated_context = None
        self._session_context = context_id

    async def _release_replaced_contexts(self, session_manager: "MCPSessionManager") -> None:
        while self._replaced_contexts:
            await session_manager._cleanup_session(self._replaced_contexts.pop())

    def _reset_connection_state(self) -> None:
        """Clear local connection state once disconnect has initiated teardown."""
        self.session = None
        self._connection_params = None
        self._connected = False
        self._session_context = None
        self._generated_context = None
        self._clear_tool_retry_safety()


class MCPStdioClient(_PooledSessionClient):
    _TRANSPORT = "stdio"

    def __init__(self, component_cache=None, tool_execution_timeout: float | None = None):
        self.session: ClientSession | None = None
        self._connection_params = None
        self._connected = False
        self._session_context: str | None = None
        self._generated_context: str | None = None
        self._replaced_contexts: list[str] = []
        self._tool_retry_safe: dict[str, bool] = {}
        self._tool_retry_safe_session: ClientSession | None = None
        self._component_cache = component_cache
        self._tool_execution_timeout = _resolve_mcp_tool_execution_timeout(tool_execution_timeout)

    async def _connect_to_server(
        self,
        command_str: str,
        env: dict[str, str] | None = None,
        *,
        current_user_id: str | UUID | None = None,
        headers: dict[str, str] | None = None,
    ) -> list[StructuredTool]:
        """Connect to an MCP stdio server after validating its command and arguments.

        Native executables receive structured arguments directly through the MCP SDK.
        Explicit shell wrappers and Windows batch scripts also require validation after
        HTTP headers are inserted, because HTTP-valid punctuation can become shell syntax.
        """
        from mcp import StdioServerParameters

        command_parts = shlex.split(command_str)
        if not command_parts:
            msg = "MCP stdio command is empty"
            raise ValueError(msg)

        command, args = command_parts[0], command_parts[1:]
        # Final pre-spawn enforcement. This must remain here even though API and
        # component call sites validate earlier: callers can instantiate this client
        # directly, and no unvalidated argv or tenant-controlled environment may reach
        # StdioServerParameters.
        validate_mcp_stdio_config(command, args, env)
        # Preserve opaque HTTP values for direct executables, but apply the shell
        # policy to the assembled argv when a wrapper will interpret those values.
        # Variables were resolved before transport selection. Treat their values as opaque.
        final_args = _inject_mcp_stdio_headers(args, validate_headers(headers))
        is_windows_batch = False
        if sys.platform == "win32":
            from mcp.os.win32.utilities import get_windows_executable_command

            # Windows can invoke cmd.exe for a batch script even with shell=False.
            # Use the SDK's resolver and pin the script whose arguments we check.
            resolved_command = get_windows_executable_command(command)
            if resolved_command.lower().endswith((".cmd", ".bat")):
                is_windows_batch = True
                command = resolved_command
        base_command = mcp_security.extract_base_command(command)
        if is_windows_batch or base_command in mcp_security.SHELL_WRAPPERS:
            # The original arguments already passed command-specific policy.
            # Header values need shell syntax checks without keyword restrictions.
            shell_chars = mcp_security.DANGEROUS_SHELL_CHARS
            if is_windows_batch or base_command == "cmd":
                shell_chars |= CMD_TOKEN_TRANSFORM_CHARS
            if any(char in arg for arg in final_args for char in shell_chars):
                # Header values may contain credentials, so omit the offending argument.
                msg = "MCP stdio arguments are unsafe for a shell wrapper; use a direct executable instead"
                raise mcp_security.MCPStdioSecurityError(msg)
        safe_env = _validate_mcp_stdio_env(env)
        if AGENTIC_MCP_MODULE in command or any(AGENTIC_MCP_MODULE in arg for arg in args):
            if not current_user_id:
                msg = "The Langflow agentic MCP server requires an authenticated user context and cannot be used here."
                raise ValueError(msg)
            # Bind the trusted identity only after validating the tenant-controlled
            # environment. Supplying this key in the config is rejected above.
            safe_env = {**safe_env, AGENTIC_USER_ID_ENV_VAR: str(current_user_id)}
        env_data: dict[str, str] = {"DEBUG": "true", "PATH": os.environ["PATH"], **safe_env}

        # Pass the validated command and assembled arguments to the MCP SDK.
        server_params = StdioServerParameters(
            command=command,
            args=final_args,
            env=env_data,
        )

        # Store connection parameters for later use in run_tool
        self._connection_params = server_params

        self._use_generated_context("default")

        tools = await self._list_tools()
        self._connected = True
        return tools

    async def connect_to_server(
        self,
        command_str: str,
        env: dict[str, str] | None = None,
        *,
        current_user_id: str | UUID | None = None,
        headers: dict[str, str] | None = None,
    ) -> list[StructuredTool]:
        """Connect to MCP server using stdio transport (SDK style)."""
        return await asyncio.wait_for(
            self._connect_to_server(command_str, env, current_user_id=current_user_id, headers=headers),
            timeout=get_settings_service().settings.mcp_server_timeout,
        )

    def _get_session_manager(self) -> MCPSessionManager:
        """Get or create session manager from component cache."""
        if not self._component_cache:
            # Fallback to instance-level session manager if no cache
            if not hasattr(self, "_session_manager"):
                self._session_manager = MCPSessionManager()
            return self._session_manager

        from lfx.services.cache.utils import CacheMiss

        session_manager = self._component_cache.get("mcp_session_manager")
        if isinstance(session_manager, CacheMiss):
            session_manager = MCPSessionManager()
            self._component_cache.set("mcp_session_manager", session_manager)
        return session_manager

    async def _get_or_create_session(self) -> ClientSession:
        """Get or create a persistent session for the current context."""
        if not self._session_context or not self._connection_params:
            msg = "Session context and connection params must be set"
            raise ValueError(msg)

        # Use cached session manager to get/create persistent session
        session_manager = self._get_session_manager()
        session = await session_manager.get_session(self._session_context, self._connection_params, "stdio")
        await self._release_replaced_contexts(session_manager)
        return session

    def _tool_span_attributes(self, tool_name: str) -> dict[str, str]:
        """Identifiers for the span: which tool, on which server, over which transport.

        The server is the command and its first argument, basenames only. That is the part that
        says which server this is (``uvx some-mcp-server``, ``python server.py``); later flags
        are left out because they can carry tokens, and the span boundary is identifiers only.
        """
        attributes = {"mcp.tool.name": tool_name, "mcp.transport": "stdio"}
        command = getattr(self._connection_params, "command", None)
        if command:
            args = getattr(self._connection_params, "args", None) or []
            server = Path(command).name
            if args:
                server = f"{server} {Path(args[0]).name}"
            attributes["mcp.server"] = server
        return attributes

    async def run_tool(self, tool_name: str, arguments: dict[str, Any], timeout: float | None = None) -> Any:  # noqa: ASYNC109
        """Run the tool, with one application span covering the call and any retries."""
        with outbound_call_span(MCP_TOOL_SPAN_NAME, self._tool_span_attributes(tool_name)) as span:
            result = await self._run_tool(tool_name, arguments, timeout)
            # MCP reports a failed tool as isError on the result rather than by raising, and the
            # caller only converts that to an exception after this span has closed. Without this
            # a failed call exports as a success and the outbound error rate is always zero.
            if getattr(result, "isError", False):
                span.record_error("ToolError")
            return result

    async def _run_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> Any:
        """Run a tool with the given arguments using context-specific session.

        Args:
            tool_name: Name of the tool to run
            arguments: Dictionary of arguments to pass to the tool
            timeout: Optional timeout in seconds. If not provided, uses the client's configured timeout.

        Returns:
            The result of the tool execution

        Raises:
            ValueError: If session is not initialized or tool execution fails
        """
        if not self._connected or not self._connection_params:
            msg = "Session not initialized or disconnected. Call connect_to_server first."
            raise ValueError(msg)

        self._use_generated_context("default")

        # Use provided timeout or fall back to client's configured timeout
        effective_timeout = timeout if timeout is not None else self._tool_execution_timeout

        max_retries = 2
        last_error_type = None
        last_error: Exception | None = None
        retry_safe = False

        for attempt in range(max_retries):
            session: ClientSession | None = None
            try:
                await logger.adebug(f"Attempting to run tool '{tool_name}' (attempt {attempt + 1}/{max_retries})")
                # Get or create persistent session
                session = await self._get_or_create_session()
                if attempt == 0:
                    session = await self._ensure_session_alive(session, effective_timeout)
                    self._invalidate_stale_retry_hints(session)
                    retry_safe = self._is_tool_retry_safe(tool_name)
                else:
                    # The replacement session has not been listed yet; fail closed for future calls.
                    self._clear_tool_retry_safety()

                result = await _call_tool_with_cancellation(
                    session,
                    tool_name,
                    arguments,
                    effective_timeout,
                )
            except Exception as e:
                last_error = e
                current_error_type = type(e).__name__
                await logger.awarning(f"Tool '{tool_name}' failed on attempt {attempt + 1}: {current_error_type} - {e}")

                # Import specific MCP error types for detection
                try:
                    is_closed_resource_error = isinstance(e, ClosedResourceError)
                    is_mcp_connection_error = isinstance(e, McpError) and "Connection closed" in str(e)
                except ImportError:
                    is_closed_resource_error = "ClosedResourceError" in str(type(e))
                    is_mcp_connection_error = "Connection closed" in str(e)
                bust_session = is_closed_resource_error or is_mcp_connection_error or _is_mcp_session_bust_error(e)

                # A server that answered with a status is not a transport fault: the branches
                # below match none of it, so it used to reach the caller as the raw TaskGroup
                # string. Retrying is pointless — the same call gets the same answer.
                if not bust_session and extract_http_status(e) is not None:
                    msg = describe_mcp_tool_failure(tool_name, None, e)
                    await logger.aerror(msg)
                    self._connected = False
                    raise ValueError(msg) from e

                # Detect timeout errors
                is_timeout_error = isinstance(e, asyncio.TimeoutError | TimeoutError)

                # Always discard dead sessions before the repeated-error guard so a retry-safe
                # tool that hits the same disconnect error on attempt 2 does not leave it pooled.
                if bust_session:
                    # Releasing only this context's reference would leave the dead
                    # session pooled for every other context that holds it.
                    if session is not None:
                        await self._discard_dead_session(session)
                    self._clear_tool_retry_safety()

                # If we're getting the same error type repeatedly, don't retry
                if last_error_type == current_error_type and attempt > 0:
                    await logger.aerror(f"Repeated {current_error_type} error for tool '{tool_name}', not retrying")
                    break

                last_error_type = current_error_type

                # Only retry mid-call disconnects when tool hints opt in.
                if bust_session and attempt < max_retries - 1 and retry_safe:
                    await logger.awarning(
                        f"MCP session connection issue for retry-safe tool '{tool_name}', "
                        "retrying with fresh session..."
                    )
                    # Add a small delay before retry
                    await asyncio.sleep(0.5)
                    continue

                if is_timeout_error:
                    msg = describe_mcp_tool_timeout(tool_name, effective_timeout)
                    await logger.aerror(msg)
                    raise ValueError(msg) from e

                # Connection failures that ran out of retries or cannot be retried mark the client disconnected,
                # except non-idempotent mid-call disconnects whose dead session was already discarded so later
                # independent calls can reconnect on a fresh pooled session.
                if isinstance(e, ConnectionError | OSError | ValueError) or bust_session:
                    msg = describe_mcp_tool_failure(tool_name, None, e)
                    non_idempotent_bust = bust_session and attempt == 0 and not retry_safe
                    if non_idempotent_bust:
                        msg = (
                            f"{msg} (not retried for non-idempotent tool; "
                            "the tool may have already run - verify its effects before running it again)"
                        )
                    await logger.aerror(msg)
                    # Clean up failed session from cache
                    if self._session_context and self._component_cache:
                        cache_key = f"mcp_session_stdio_{self._session_context}"
                        self._component_cache.delete(cache_key)
                    if not non_idempotent_bust:
                        self._connected = False
                    raise ValueError(msg) from e
                # Re-raise unexpected errors
                raise
            else:
                await logger.adebug(f"Tool '{tool_name}' completed successfully")
                return result

        # This should never be reached due to the exception handling above
        msg = f"Failed to run tool '{tool_name}': Maximum retries exceeded with repeated {last_error_type} errors"
        await logger.aerror(msg)
        raise ValueError(msg) from last_error

    async def disconnect(self):
        """Properly close the connection and clean up resources."""
        # For stdio transport, there is no remote session to terminate explicitly
        # The session cleanup happens when the background task is cancelled

        # Clean up local session using the session manager
        session_manager = self._get_session_manager()
        try:
            await self._release_replaced_contexts(session_manager)
            if self._session_context:
                await session_manager._cleanup_session(self._session_context)
        finally:
            self._reset_connection_state()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.disconnect()


class MCPStreamableHttpClient(_PooledSessionClient):
    _TRANSPORT = "streamable_http"

    def __init__(self, component_cache=None, tool_execution_timeout: float | None = None):
        self.session: ClientSession | None = None
        self._connection_params = None
        self._connected = False
        self._session_context: str | None = None
        self._generated_context: str | None = None
        self._replaced_contexts: list[str] = []
        self._tool_retry_safe: dict[str, bool] = {}
        self._tool_retry_safe_session: ClientSession | None = None
        self._component_cache = component_cache
        self._tool_execution_timeout = _resolve_mcp_tool_execution_timeout(tool_execution_timeout)

    def _get_session_manager(self) -> MCPSessionManager:
        """Get or create session manager from component cache."""
        if not self._component_cache:
            # Fallback to instance-level session manager if no cache
            if not hasattr(self, "_session_manager"):
                self._session_manager = MCPSessionManager()
            return self._session_manager

        from lfx.services.cache.utils import CacheMiss

        session_manager = self._component_cache.get("mcp_session_manager")
        if isinstance(session_manager, CacheMiss):
            session_manager = MCPSessionManager()
            self._component_cache.set("mcp_session_manager", session_manager)
        return session_manager

    async def validate_url(self, url: str | None) -> tuple[bool, str]:
        """Validate the Streamable HTTP URL before attempting connection."""
        try:
            parsed = urlparse(url)
            if not parsed.scheme or not parsed.netloc:
                return False, "Invalid URL format. Must include scheme (http/https) and host."
        except (ValueError, OSError) as e:
            return False, f"URL validation error: {e!s}"
        return True, ""

    async def _connect_to_server(
        self,
        url: str | None,
        headers: dict[str, str] | None = None,
        timeout_seconds: int = 30,
        sse_read_timeout_seconds: int = 30,
        *,
        verify_ssl: bool = True,
        allow_sse_fallback: bool = True,
        preferred_transport: str | None = None,
    ) -> list[StructuredTool]:
        """Connect to MCP server using Streamable HTTP transport with SSE fallback (SDK style).

        ``preferred_transport="sse"`` connects over legacy SSE directly, without a Streamable HTTP probe.
        """
        # Sanitize resolved headers without expanding placeholder text inside credentials.
        validated_headers = validate_headers(headers)

        if url is None:
            msg = "URL is required for StreamableHTTP or SSE mode"
            raise ValueError(msg)

        # Only validate URL if we don't have a cached session
        # This avoids expensive HTTP validation calls when reusing sessions
        if not self._connected or not self._connection_params:
            is_valid, error_msg = await self.validate_url(url)
            if not is_valid:
                msg = f"Invalid Streamable HTTP or SSE URL ({url}): {error_msg}"
                raise ValueError(msg)
            # Store connection parameters for later use in run_tool
            # Include SSE read timeout for fallback and SSL verification option
            self._connection_params = {
                "url": url,
                "headers": validated_headers,
                "timeout_seconds": timeout_seconds,
                "sse_read_timeout_seconds": sse_read_timeout_seconds,
                "verify_ssl": verify_ssl,
            }
        elif headers:
            self._connection_params["headers"] = validated_headers
        # Session reuse must respect the caller's transport policy.
        self._connection_params["allow_sse_fallback"] = allow_sse_fallback
        self._connection_params["preferred_transport"] = preferred_transport

        self._use_generated_context("default_http")

        # Get or create a persistent session (will try Streamable HTTP, then selective SSE fallback)
        try:
            tools = await self._list_tools()
        except Exception:
            self._connected = False
            await self._discard_server_sessions()
            raise
        self._connected = True
        return tools

    async def connect_to_server(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        sse_read_timeout_seconds: int = 30,
        *,
        verify_ssl: bool = True,
        allow_sse_fallback: bool = True,
        preferred_transport: str | None = None,
    ) -> list[StructuredTool]:
        """Connect to MCP server using Streamable HTTP with SSE fallback transport (SDK style)."""
        return await asyncio.wait_for(
            self._connect_to_server(
                url,
                headers,
                sse_read_timeout_seconds=sse_read_timeout_seconds,
                verify_ssl=verify_ssl,
                allow_sse_fallback=allow_sse_fallback,
                preferred_transport=preferred_transport,
            ),
            timeout=get_settings_service().settings.mcp_server_timeout,
        )

    @property
    def server_info(self) -> MCPServerInfo | None:
        """``serverInfo`` from the last handshake, when the server sent one."""
        return server_info_from_session(self.session)

    async def _get_or_create_session(self) -> ClientSession:
        """Get or create a persistent session for the current context."""
        if not self._session_context or not self._connection_params:
            msg = "Session context and params must be set"
            raise ValueError(msg)

        # Use cached session manager to get/create persistent session
        session_manager = self._get_session_manager()
        # Cache session so we can access server-assigned session_id later for DELETE
        self.session = await session_manager.get_session(
            self._session_context, self._connection_params, "streamable_http"
        )
        await self._release_replaced_contexts(session_manager)
        return self.session

    async def _terminate_remote_session(self) -> None:
        """Attempt to explicitly terminate the remote MCP session via HTTP DELETE (best-effort)."""
        # A rejected connection has no validated session and must not send credentials during cleanup.
        http_connection = getattr(self.session, "__dict__", {}).get(_HTTP_CONNECTION_ATTR)
        if not isinstance(http_connection, _MCPHTTPConnection):
            return

        url = http_connection.url

        # Retrieve session id from the underlying SDK if exposed
        session_id = None
        if getattr(self, "session", None) is not None:
            # Common attributes in MCP python SDK: `session_id` or `id`
            session_id = getattr(self.session, "session_id", None) or getattr(self.session, "id", None)

        headers = dict(http_connection.headers)
        if session_id:
            headers["Mcp-Session-Id"] = str(session_id)

        try:
            async with http_connection.client_factory(timeout=httpx.Timeout(5.0)) as client:
                await client.delete(url, headers=headers)
        except Exception as e:  # noqa: BLE001
            # DELETE is advisory—log and continue
            logger.debug(f"Unable to send session DELETE to '{url}': {e}")

    def _tool_span_attributes(self, tool_name: str) -> dict[str, str]:
        """Identifiers for the span: which tool, on which server, over which transport.

        The transport is read from the session manager rather than hardcoded, because this class
        also serves SSE: ``MCPSseClient`` is an alias for it, and a streamable-http server can
        fall back to SSE at runtime. A literal would label those calls streamable_http.

        The server is the host, never the full URL: a URL can carry credentials in its query
        string, which is the leak the export boundary exists to strip.
        """
        attributes = {"mcp.tool.name": tool_name, "mcp.transport": "streamable_http"}
        params = self._connection_params
        if isinstance(params, dict) and params.get("url"):
            session_manager = self._get_session_manager()
            server_key = session_manager._get_server_key(params, "streamable_http")
            attributes["mcp.transport"] = session_manager._transport_preference.get(server_key, "streamable_http")
            host = urlparse(params["url"]).netloc.rsplit("@", maxsplit=1)[-1]
            if host:
                attributes["mcp.server"] = host
        return attributes

    async def run_tool(self, tool_name: str, arguments: dict[str, Any], timeout: float | None = None) -> Any:  # noqa: ASYNC109
        """Run the tool, with one application span covering the call and any retries."""
        with outbound_call_span(MCP_TOOL_SPAN_NAME, self._tool_span_attributes(tool_name)) as span:
            result = await self._run_tool(tool_name, arguments, timeout)
            # See the stdio client: MCP reports tool failure in the result, not by raising.
            if getattr(result, "isError", False):
                span.record_error("ToolError")
            return result

    async def _run_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> Any:
        """Run a tool with the given arguments using context-specific session.

        Args:
            tool_name: Name of the tool to run
            arguments: Dictionary of arguments to pass to the tool
            timeout: Optional timeout in seconds. If not provided, uses the client's configured timeout.

        Returns:
            The result of the tool execution

        Raises:
            ValueError: If session is not initialized or tool execution fails
        """
        if not self._connected or not self._connection_params:
            msg = "Session not initialized or disconnected. Call connect_to_server first."
            raise ValueError(msg)

        self._use_generated_context("default_http")

        # Use provided timeout or fall back to client's configured timeout
        effective_timeout = timeout if timeout is not None else self._tool_execution_timeout

        max_retries = 2
        last_error_type = None
        last_error: Exception | None = None
        retry_safe = False

        for attempt in range(max_retries):
            session: ClientSession | None = None
            try:
                await logger.adebug(f"Attempting to run tool '{tool_name}' (attempt {attempt + 1}/{max_retries})")
                # Get or create persistent session
                session = await self._get_or_create_session()
                if attempt == 0:
                    session = await self._ensure_session_alive(session, effective_timeout)
                    self._invalidate_stale_retry_hints(session)
                    retry_safe = self._is_tool_retry_safe(tool_name)
                else:
                    # The replacement session has not been listed yet; fail closed for future calls.
                    self._clear_tool_retry_safety()

                result = await _call_tool_with_cancellation(
                    session,
                    tool_name,
                    arguments,
                    effective_timeout,
                )
            except Exception as e:
                last_error = e
                current_error_type = type(e).__name__
                await logger.awarning(f"Tool '{tool_name}' failed on attempt {attempt + 1}: {current_error_type} - {e}")

                bust_session = _is_mcp_session_bust_error(e)

                # A server that answered with a status is not a transport fault: the branches
                # below match none of it, so it used to reach the caller as the raw TaskGroup
                # string. Retrying is pointless — the same call gets the same answer.
                if not bust_session and extract_http_status(e) is not None:
                    msg = describe_mcp_tool_failure(tool_name, (self._connection_params or {}).get("url"), e)
                    await logger.aerror(msg)
                    self._connected = False
                    raise ValueError(msg) from e

                # Detect timeout errors
                is_timeout_error = isinstance(e, asyncio.TimeoutError | TimeoutError)

                # Always discard dead sessions before the repeated-error guard so a retry-safe
                # tool that hits the same disconnect error on attempt 2 does not leave it pooled.
                if bust_session:
                    if session is not None:
                        await self._discard_dead_session(session)
                    self._clear_tool_retry_safety()

                # If we're getting the same error type repeatedly, don't retry
                if last_error_type == current_error_type and attempt > 0:
                    await logger.aerror(f"Repeated {current_error_type} error for tool '{tool_name}', not retrying")
                    break

                last_error_type = current_error_type

                if bust_session and attempt < max_retries - 1 and retry_safe:
                    await logger.awarning(
                        f"MCP session issue for retry-safe tool '{tool_name}', retrying with fresh session..."
                    )
                    await asyncio.sleep(0.5)
                    continue

                if is_timeout_error:
                    msg = describe_mcp_tool_timeout(tool_name, effective_timeout)
                    await logger.aerror(msg)
                    raise ValueError(msg) from e

                # Connection failures that ran out of retries or cannot be retried mark the client disconnected,
                # except non-idempotent mid-call disconnects whose dead session was already discarded so later
                # independent calls can reconnect on a fresh pooled session.
                if isinstance(e, ConnectionError | OSError | ValueError) or bust_session:
                    msg = describe_mcp_tool_failure(tool_name, (self._connection_params or {}).get("url"), e)
                    non_idempotent_bust = bust_session and attempt == 0 and not retry_safe
                    if non_idempotent_bust:
                        msg = (
                            f"{msg} (not retried for non-idempotent tool; "
                            "the tool may have already run - verify its effects before running it again)"
                        )
                    await logger.aerror(msg)
                    # Clean up failed session from cache
                    if self._session_context and self._component_cache:
                        cache_key = f"mcp_session_http_{self._session_context}"
                        self._component_cache.delete(cache_key)
                    if not non_idempotent_bust:
                        self._connected = False
                    raise ValueError(msg) from e
                # Re-raise unexpected errors
                raise
            else:
                await logger.adebug(f"Tool '{tool_name}' completed successfully")
                return result

        # This should never be reached due to the exception handling above
        msg = f"Failed to run tool '{tool_name}': Maximum retries exceeded with repeated {last_error_type} errors"
        await logger.aerror(msg)
        raise ValueError(msg) from last_error

    async def disconnect(self):
        """Properly close the connection and clean up resources."""
        # Attempt best-effort remote session termination first
        try:
            await self._terminate_remote_session()

            # Clean up local session using the session manager
            session_manager = self._get_session_manager()
            await self._release_replaced_contexts(session_manager)
            if self._session_context:
                await session_manager._cleanup_session(self._session_context)
        finally:
            self._reset_connection_state()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.disconnect()


# Backward compatibility: MCPSseClient is now an alias for MCPStreamableHttpClient
# The new client supports both Streamable HTTP and SSE with automatic fallback
MCPSseClient = MCPStreamableHttpClient


def _internal_mcp_hosts() -> set[str]:
    """Operator-allowlisted internal MCP hosts (lowercased ``host`` / ``host:port``), or empty.

    Empty by default (feature off / unset) so nothing is treated as internal — the fail-closed
    baseline for outbound end-user header injection.
    """
    try:
        from lfx.services.deps import get_settings_service

        raw = get_settings_service().settings.serving_internal_mcp_hosts
    except (ImportError, AttributeError):
        return set()
    if not raw:
        return set()
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def _is_internal_mcp_target(url: str) -> bool:
    """Whether ``url``'s host is on the internal allowlist (exact host, or host:port).

    Userinfo is stripped before matching (mirrors the session-key host parse elsewhere). A bare
    ``host`` allowlist entry matches any port; a ``host:port`` entry matches only that port.
    """
    allowed = _internal_mcp_hosts()
    if not allowed:
        return False
    netloc = urlparse(url).netloc.rsplit("@", maxsplit=1)[-1].lower()
    if not netloc:
        return False
    candidates = {netloc}
    # Also consider the bare host (strip a trailing :port; leave bracketed IPv6 intact).
    if not netloc.startswith("[") and ":" in netloc:
        candidates.add(netloc.rsplit(":", maxsplit=1)[0])
    return bool(candidates & allowed)


def _maybe_inject_end_user_header(headers: dict, url: str, end_user_id: str | None) -> dict:
    """Append the serving end-user identity header for INTERNAL/owned MCP targets only.

    Fail-closed: the end-user id is PII, so it is forwarded ONLY when (a) an id is present,
    (b) the serving end-user header feature is configured, and (c) the target host is on the
    operator's internal allowlist. External servers — or any run without an end user / with the
    feature off — get the headers unchanged. This is what lets a sibling project on the same
    plane attribute the call to the same end user without leaking identity off-deployment.
    """
    if not end_user_id:
        return headers
    try:
        from lfx.services.deps import get_settings_service

        header_name = get_settings_service().settings.serving_end_user_header
    except (ImportError, AttributeError):
        header_name = None
    if not header_name or not _is_internal_mcp_target(url):
        return headers
    return validate_headers({**(headers or {}), header_name: end_user_id})


async def update_tools(
    server_name: str,
    server_config: dict,
    mcp_stdio_client: MCPStdioClient | None = None,
    mcp_streamable_http_client: MCPStreamableHttpClient | None = None,
    mcp_sse_client: MCPStreamableHttpClient | None = None,  # Backward compatibility
    request_variables: dict[str, str] | None = None,
    tool_execution_timeout: float | None = None,
    current_user_id: str | UUID | None = None,
    end_user_id: str | None = None,
    url_variables: dict[str, str] | None = None,
    pinned_spec: PinnedServerSpec | None = None,
    pinned_provider: str | None = None,
    *,
    strict_variables: bool = False,
) -> tuple[str, list[StructuredTool], dict[str, StructuredTool]]:
    """Fetch server config and update available tools.

    Args:
        server_name: Name of the MCP server
        server_config: Server configuration dictionary
        mcp_stdio_client: Optional stdio client instance
        mcp_streamable_http_client: Optional streamable HTTP client instance
        mcp_sse_client: Optional SSE client instance (backward compatibility)
        request_variables: Optional dict of global variables to resolve in headers. On a run
            these carry the caller's ``X-Langflow-Global-Var-*`` values, so they are trusted
            for headers only.
        url_variables: Global variables trusted to resolve the target URL. Kept separate from
            ``request_variables`` on purpose: resolving the URL from caller-supplied values
            would let whoever calls a flow choose where it connects — and the resolved
            credential headers travel to that destination. SSRF validation rejects internal
            targets, not an arbitrary external one.
        tool_execution_timeout: Optional timeout in seconds for tool execution (int or float)
        current_user_id: Authenticated user id of the caller. Injected into the env of the
            internal agentic MCP server (``langflow.agentic.mcp``) at spawn time so its tools are
            scoped to this user. Never sourced from the (tenant-controlled) server config.
        end_user_id: Serving-plane end-user identity of the run. Forwarded as the end-user header
            ONLY to operator-allowlisted internal hosts (fail-closed); external servers never
            receive it. None / feature-off means no header is appended (BC).
        pinned_spec: Optional contract checked against raw discovery before schema conversion.
        pinned_provider: Provider identifier attached to pinned-contract errors.
        strict_variables: Refuse unresolved placeholders for an authoritative deployment account.
    """
    if server_config is None:
        server_config = {}
    if not server_name:
        return "", [], {}

    if mcp_stdio_client is None:
        mcp_stdio_client = MCPStdioClient(tool_execution_timeout=tool_execution_timeout)
    # Update timeout on existing client only if a new timeout is provided.
    # Route through _resolve_mcp_tool_execution_timeout so that negative values
    # (entered before UI validation fires) never reach asyncio.wait_for.
    elif tool_execution_timeout is not None:
        mcp_stdio_client._tool_execution_timeout = _resolve_mcp_tool_execution_timeout(tool_execution_timeout)

    # Backward compatibility: accept mcp_sse_client parameter
    if mcp_streamable_http_client is None:
        if mcp_sse_client is not None:
            mcp_streamable_http_client = mcp_sse_client
            # Set timeout on the aliased client if provided
            if tool_execution_timeout is not None:
                mcp_streamable_http_client._tool_execution_timeout = _resolve_mcp_tool_execution_timeout(
                    tool_execution_timeout
                )
        else:
            mcp_streamable_http_client = MCPStreamableHttpClient(tool_execution_timeout=tool_execution_timeout)
    # Update timeout on existing client only if a new timeout is provided
    elif tool_execution_timeout is not None:
        mcp_streamable_http_client._tool_execution_timeout = _resolve_mcp_tool_execution_timeout(tool_execution_timeout)

    # Fetch server config from backend
    # Determine mode from config, defaulting to Streamable_HTTP if URL present
    mode = server_config.get("mode", "")
    if not mode:
        mode = "Stdio" if "command" in server_config else "Streamable_HTTP" if "url" in server_config else ""

    command = server_config.get("command", "")
    url = resolve_global_variables_in_url(
        server_config.get("url", ""), url_variables, strict_variables=strict_variables
    )
    tools = []
    headers = _process_headers(
        server_config.get("headers", {}),
        request_variables,
        strict_variables=strict_variables,
        credential_url=url if mode in {"Streamable_HTTP", "SSE"} else None,
    )

    try:
        await _validate_connection_params(mode, command, url)
    except ValueError as e:
        logger.error(f"Invalid MCP server configuration for '{server_name}': {e}")
        raise

    # Determine connection type and parameters
    client: MCPStdioClient | MCPStreamableHttpClient | None = None
    if mode == "Stdio":
        args = list(server_config.get("args", []))
        # Resolved from the database set only, never from request_variables: env is handed
        # to a spawned process, so a caller-populated value is a worse hand-off than a URL.
        # Left literal, the reference the scrub writes would reach the subprocess as its key.
        env = _resolve_global_variables_in_headers(
            server_config.get("env", {}) or {}, url_variables, strict_variables=strict_variables
        )
        # SECURITY: A tenant-built flow can embed this stdio config directly in the
        # MCPTools component value, bypassing REST-layer model validation. Enforce the
        # shared policy here, then enforce it again at the final process-spawn boundary.
        validate_mcp_stdio_config(command, args, env)

        is_agentic_server = AGENTIC_MCP_MODULE in command or any(AGENTIC_MCP_MODULE in arg for arg in args)
        if is_agentic_server and not current_user_id:
            msg = "The Langflow agentic MCP server requires an authenticated user context and cannot be used here."
            raise ValueError(msg)
        # `command` is a structured executable field, not a shell fragment. Keeping it
        # intact preserves legitimate executable paths that contain spaces.
        full_command = shlex.join([command, *args])
        if is_agentic_server and headers:
            tools = await mcp_stdio_client.connect_to_server(
                full_command,
                env,
                current_user_id=current_user_id,
                headers=headers,
            )
        elif is_agentic_server:
            tools = await mcp_stdio_client.connect_to_server(full_command, env, current_user_id=current_user_id)
        elif headers:
            tools = await mcp_stdio_client.connect_to_server(full_command, env, headers=headers)
        else:
            tools = await mcp_stdio_client.connect_to_server(full_command, env)
        client = mcp_stdio_client
    elif mode in ["Streamable_HTTP", "SSE"]:
        # Streamable HTTP connection with SSE fallback
        # SECURITY: a tenant-embedded MCP HTTP config could point at an internal service or
        # the cloud-metadata endpoint. Guard the URL with the same SSRF posture as other
        # outbound fetches (no-op when SSRF protection is disabled / host is allowlisted).
        await asyncio.to_thread(validate_strict_url_for_ssrf_or_raise, url)
        # Serving-plane: forward the end-user identity to a SIBLING project (an operator-
        # allowlisted internal host) so it attributes the run to the same end user. Fail-closed —
        # external hosts never receive the PII header; no-op when the feature is off / no end user.
        headers = _maybe_inject_end_user_header(headers, url, end_user_id)
        verify_ssl = server_config.get("verify_ssl", True)
        try:
            # Explicit SSE mode skips the Streamable HTTP probe; legacy servers reject it with HTTP 400.
            transport_kwargs = {"preferred_transport": "sse"} if mode == "SSE" else {}
            tools = await mcp_streamable_http_client.connect_to_server(
                url,
                headers=headers,
                verify_ssl=verify_ssl,
                # Pinned presets set this to False so the pinned transport is the only one tried.
                allow_sse_fallback=bool(server_config.get("allow_sse_fallback", True)),
                **transport_kwargs,
            )
        except Exception as exc:
            # A rejected credential otherwise surfaced as "unhandled errors in a TaskGroup",
            # naming neither the target nor the fact that authentication was the problem.
            detail = describe_mcp_connection_failure(server_name, url, exc)
            logger.error(detail)
            raise ConnectionError(detail) from exc
        client = mcp_streamable_http_client
    else:
        logger.error(f"Invalid MCP server mode for '{server_name}': {mode}")
        return "", [], {}

    if pinned_spec is not None:
        # Validate raw schemas before conversion can drop or reshape pinned tools.
        enforce_pinned_tools(
            pinned_spec,
            tools,
            provider=pinned_provider,
            server_label=server_name,
            server_info=mcp_streamable_http_client.server_info,
        )
        # Grant-dependent extras are outside the component's contract. Exclude
        # them before conversion so they never enter its cache or tool descriptions.
        tools = [tool for tool in tools if tool.name in pinned_spec.names]

    if not tools or not client or not client._connected:
        logger.warning(f"No tools available from MCP server '{server_name}' or connection failed")
        return "", [], {}

    tool_list = []
    tool_cache: dict[str, StructuredTool] = {}
    for tool in tools:
        if not tool or not hasattr(tool, "name"):
            continue
        try:
            args_schema = create_input_schema_from_json_schema(tool.inputSchema)
            if not args_schema:
                logger.warning(f"Could not create schema for tool '{tool.name}' from server '{server_name}'")
                continue

            # Create a custom StructuredTool that bypasses schema validation
            class MCPStructuredTool(StructuredTool):
                _tool_call_id_key = "_lf_tool_call_id"

                def _to_args_and_kwargs(
                    self, tool_input: str | dict, tool_call_id: str | None
                ) -> tuple[tuple, dict[str, Any]]:
                    """Normalize MCP tool input before LangChain validates it."""
                    if isinstance(tool_input, str):
                        try:
                            parsed_input = json.loads(tool_input)
                        except json.JSONDecodeError:
                            parsed_input = {"input": tool_input}
                    else:
                        parsed_input = tool_input or {}

                    with _failure_goes_to_the_model(tool_call_id):
                        converted_input = self._convert_parameters(parsed_input)
                    tool_args, tool_kwargs = super()._to_args_and_kwargs(converted_input, tool_call_id)
                    if tool_call_id is not None:
                        tool_kwargs[self._tool_call_id_key] = tool_call_id
                    return tool_args, tool_kwargs

                def _run(self, *args: Any, config: RunnableConfig, run_manager=None, **kwargs: Any) -> tuple[Any, Any]:
                    """Return converted content plus the raw MCP result as artifact."""
                    tool_call_id = kwargs.pop(self._tool_call_id_key, None)
                    with _failure_goes_to_the_model(tool_call_id):
                        raw = super()._run(*args, config=config, run_manager=run_manager, **kwargs)
                    content = _convert_mcp_result(raw) if tool_call_id and hasattr(raw, "content") else raw
                    return content, raw

                async def _arun(
                    self, *args: Any, config: RunnableConfig, run_manager=None, **kwargs: Any
                ) -> tuple[Any, Any]:
                    """Return converted content plus the raw MCP result as artifact."""
                    tool_call_id = kwargs.pop(self._tool_call_id_key, None)
                    with _failure_goes_to_the_model(tool_call_id):
                        raw = await super()._arun(*args, config=config, run_manager=run_manager, **kwargs)
                    content = _convert_mcp_result(raw) if tool_call_id and hasattr(raw, "content") else raw
                    return content, raw

                def _convert_parameters(self, input_dict):
                    if not input_dict or not isinstance(input_dict, dict):
                        return input_dict

                    converted_dict = {}
                    original_fields = set(self.args_schema.model_fields.keys())

                    for key, value in input_dict.items():
                        if key in original_fields:
                            # Field exists as-is
                            converted_dict[key] = value
                        else:
                            # Try to convert camelCase to snake_case
                            snake_key = _camel_to_snake(key)
                            if snake_key in original_fields:
                                converted_dict[snake_key] = value
                            else:
                                # Keep original key (may be flattened e.g. params.search)
                                converted_dict[key] = value

                    unflattened = maybe_unflatten_dict(converted_dict)
                    # Normalize: convert JSON strings to dict for nested model params
                    normalized = _normalize_arguments_for_mcp(unflattened, self.args_schema, self.name)
                    # Preserve extra keys not in schema (e.g. flattened keys)
                    schema_fields = set(self.args_schema.model_fields.keys())
                    for key, value in unflattened.items():
                        if key not in schema_fields and key not in normalized:
                            normalized[key] = value
                    return normalized

            if not MCPStructuredTool.__pydantic_complete__:
                MCPStructuredTool.model_rebuild(
                    _types_namespace={
                        "Annotated": Annotated,
                        "ArgsSchema": ArgsSchema,
                        "SkipValidation": SkipValidation,
                    }
                )

            tool_obj = MCPStructuredTool(
                name=tool.name,
                description=tool.description or "",
                args_schema=args_schema,
                func=create_tool_func(tool.name, args_schema, client),
                coroutine=create_tool_coroutine(tool.name, args_schema, client),
                tags=[tool.name],
                metadata={
                    "server_name": server_name,
                    # The raw JSON Schemas are kept alongside the derived args schema so a
                    # pinned component can compare what the server actually published
                    # (``create_input_schema_from_json_schema`` above is lossy).
                    "input_schema": getattr(tool, "inputSchema", None),
                    "output_schema": getattr(tool, "outputSchema", None),
                },
                response_format="content_and_artifact",
                handle_tool_error=True,
            )

            tool_list.append(tool_obj)
            tool_cache[tool.name] = tool_obj
        except (ConnectionError, TimeoutError, OSError, ValueError) as e:
            logger.error(f"Failed to create tool '{tool.name}' from server '{server_name}': {e}")
            msg = f"Failed to create tool '{tool.name}' from server '{server_name}': {e}"
            raise ValueError(msg) from e
        except (TypeError, AttributeError, KeyError, NameError, RecursionError) as e:
            # Per-tool resilience (#11229): isolate one bad schema, keep the rest of the toolset.
            logger.exception(
                f"Skipping tool '{getattr(tool, 'name', '<unknown>')}' from MCP server "
                f"'{server_name}' due to schema-processing error: "
                f"{type(e).__name__}: {e}. inputSchema={getattr(tool, 'inputSchema', None)!r}"
            )
            continue

    logger.info(f"Successfully loaded {len(tool_list)} tools from MCP server '{server_name}'")
    return mode, tool_list, tool_cache
