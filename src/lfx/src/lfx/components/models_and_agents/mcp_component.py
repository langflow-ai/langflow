from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from types import UnionType
from typing import Any, cast, get_args, get_origin

from langchain_core.tools import StructuredTool  # noqa: TC002
from pydantic import BaseModel

from lfx.base.agents.utils import maybe_unflatten_dict, safe_cache_get, safe_cache_set
from lfx.base.mcp.constants import MCP_SERVER_SET_BY_TWEAK
from lfx.base.mcp.util import (
    MCPStdioClient,
    MCPStreamableHttpClient,
    config_uses_global_variables,
    update_tools,
)
from lfx.base.tools.constants import TOOL_OUTPUT_DISPLAY_NAME, TOOL_OUTPUT_NAME
from lfx.custom.custom_component.component_with_cache import ComponentWithCache
from lfx.inputs.inputs import InputTypes  # noqa: TC001
from lfx.io import BoolInput, DictInput, DropdownInput, FloatInput, McpInput, MessageTextInput, Output
from lfx.io.schema import schema_to_langflow_inputs
from lfx.log.logger import logger
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message
from lfx.services.deps import session_scope
from lfx.services.variable.exceptions import RuntimeVariableError


def resolve_mcp_config(
    server_name: str,  # noqa: ARG001
    server_config_from_value: dict | None,
    server_config_from_db: dict | None,
) -> dict | None:
    """Resolve MCP server config with proper precedence.

    Resolves the configuration for an MCP server with the following precedence:
    1. Database config (takes priority) - ensures edits are reflected
    2. Config from value/tweaks (fallback) - allows REST API to provide config for new servers

    Args:
        server_name: Name of the MCP server
        server_config_from_value: Config provided via value/tweaks (optional)
        server_config_from_db: Config from database (optional)

    Returns:
        Final config to use (DB takes priority, falls back to value)
        Returns None if no config found in either location
    """
    if server_config_from_db:
        return server_config_from_db
    return server_config_from_value


# TODO(legacy-cleanup): This file is ~800 lines, over the 500-line guideline. Split
# helper functions (resolve_mcp_config, connection resolution) from the MCPToolsComponent
# orchestration logic in a follow-up PR.
class MCPToolsComponent(ComponentWithCache):
    """MCP Tools component.

    Behaviour notes:
    - Stale agent tools vs server were caused by Langflow caching the Toolset output
      (``Output.cache=True`` plus the persisted ``output.value`` in saved flow JSON), not
      only by the user-facing "Use Cached Server" (``use_cache``) toggle. ``_build_tool_output``
      declares the Toolset output with ``cache=False`` and ``map_outputs`` overrides the
      persisted value for existing flows so every run resolves a fresh tool list.
    - ``update_tool_list`` is serialized with an ``asyncio.Lock`` so concurrent calls do not
      share the same Streamable HTTP client session; overlapping POST/DELETE cycles otherwise
      surface as HTTP 404 and the MCP SDK reports ``Session terminated``.
    - All diagnostic logs are at DEBUG level to avoid swamping logs on hot paths (an agent
      may call ``_get_tools`` per step). Header values are never logged; only header *keys*.
    """

    # Short-lived in-memory cache window (seconds) for ``_get_tools``. When the
    # same session and caller context are used again within this window, agent steps
    # can reuse the tool list. Set to ``0`` to disable. This is
    # distinct from the "Use Cached Server" (``use_cache``) toggle which only
    # controls the shared cross-request server cache.
    TOOL_TTL_SECS: int = 30
    # Upper bound on the per-component-lineage TTL cache. Oldest entries are evicted
    # when the cap is reached. Keeps memory bounded for flows where the same
    # component handles many rotating auth contexts (e.g. per-tenant tokens).
    TOOL_TTL_MAX_ENTRIES: int = 32
    # Upper bound on the shared cross-request ``servers`` cache. Each
    # server and session combination can add entries even without header changes.
    SHARED_SERVERS_CACHE_MAX_ENTRIES: int = 64
    SHARED_SELECTIONS_CACHE_MAX_ENTRIES: int = 64

    schema_inputs: list = []
    tools: list[StructuredTool] = []
    _not_load_actions: bool = False
    _tool_cache: dict = {}
    _last_selected_server: str | None = None  # Cache for the last selected server

    def __init__(self, **data) -> None:
        super().__init__(**data)
        # Initialize cache keys to avoid CacheMiss when accessing them
        self._ensure_cache_structure()

        self._initialize_mcp_clients()
        self._discovery_clients_used = False
        # Serialize updates to the component's discovery state.
        self._update_tool_list_lock = asyncio.Lock()
        # Per-component-lineage TTL cache for ``_get_tools``:
        # {cache_key: (monotonic_ts, tools, server_config)}. Freshly instantiated components get their own
        # dict; ``__deepcopy__`` shares it only with that component's invocation copies.
        # A class-level dict would instead expose entries to every MCPToolsComponent in the
        # process, leaking tool lists across tenants that happen to hash to the same key.
        self._ttl_tool_cache: dict[str, tuple[float, list, dict]] = {}

    def _initialize_mcp_clients(self) -> None:
        self.stdio_client = MCPStdioClient(component_cache=self._shared_component_cache)
        self.streamable_http_client = MCPStreamableHttpClient(component_cache=self._shared_component_cache)

    def __deepcopy__(self, memo: dict) -> MCPToolsComponent:
        """Keep the per-component tool cache available to isolated invocation copies."""
        component_copy = cast("MCPToolsComponent", super().__deepcopy__(memo))
        # Component tools are deep-copied for every invocation to isolate mutable inputs.
        # Those copies belong to the same component execution lineage, so sharing this
        # bounded, auth-scoped cache preserves its TTL without exposing it to independently
        # instantiated components.
        component_copy._vertex = self._vertex  # noqa: SLF001
        component_copy._ttl_tool_cache = self._ttl_tool_cache  # noqa: SLF001
        return component_copy

    def _ensure_cache_structure(self):
        """Ensure the cache has the required structure."""
        # Check if servers key exists and is not CacheMiss
        servers_value = safe_cache_get(self._shared_component_cache, "servers")
        if servers_value is None:
            safe_cache_set(self._shared_component_cache, "servers", {})

    def _normalized_headers_for_cache(self) -> dict[str, str]:
        """Component headers as a dict for stable cache keying (auth / tweaks)."""
        component_headers = getattr(self, "headers", None) or []
        if isinstance(component_headers, list):
            return {
                str(item["key"]): str(item["value"])
                for item in component_headers
                if isinstance(item, dict) and "key" in item and "value" in item
            }
        if isinstance(component_headers, dict):
            return {str(k): str(v) for k, v in component_headers.items()}
        return {}

    def _normalize_tool_execution_timeout(self) -> float | None:
        """Normalize the timeout input and reject negative values with a field-specific error."""
        timeout_value = getattr(self, "tool_execution_timeout", 0.0)

        if timeout_value in (None, ""):
            return None

        try:
            val = float(timeout_value)
        except (ValueError, TypeError):
            return None

        if val < 0:
            msg = "Tool Execution Timeout must be greater than or equal to 0."
            raise ValueError(msg)

        return val if val else None

    def _mcp_servers_cache_key(self, server_name: str, server_config: dict | None = None) -> str:
        """Scope both tool caches to a Langflow session and the current caller context."""
        graph = getattr(getattr(self, "_vertex", None), "graph", None)
        session_id = getattr(graph, "session_id", None)
        if not server_name or not session_id:
            return ""

        raw_timeout = getattr(self, "tool_execution_timeout", 0.0) or 0.0
        cache_data = {
            "user_id": self._mcp_cache_user_id(),
            "flow_id": str(getattr(graph, "flow_id", None) or ""),
            "session_id": session_id,
            "end_user_id": getattr(graph, "end_user_id", None),
            # The flow ID can be used as a default session ID. Request overrides can
            # resolve the same header template to different credentials in that session.
            "request_variables": (getattr(graph, "context", None) or {}).get("request_variables") or {},
            "headers": self._normalized_headers_for_cache(),
            "timeout": max(0.0, float(raw_timeout)),
            "verify_ssl": getattr(self, "verify_ssl", True),
            "config": server_config or {},
            # Ignore tool clients cached before server variable access was scoped.
            "managed_server_variables": True,
        }

        try:
            payload = json.dumps(cache_data, sort_keys=True)
        except (TypeError, ValueError):
            return ""
        digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
        return f"{server_name}:{digest}"

    def _mcp_selected_server_cache_key(self, build_config: dict) -> str | None:
        """Keep selection history within the authenticated editor node's flow."""
        user_id = self._mcp_cache_user_id()
        flow_id = getattr(self, "_flow_id", None)
        node_context = build_config.get("_frontend_node_id")
        node_id = node_context.get("value") if isinstance(node_context, dict) else None
        if not user_id or not flow_id or not isinstance(node_id, str) or not node_id:
            return None
        payload = json.dumps([user_id, str(flow_id), node_id])
        return f"mcp_selected_server:{hashlib.sha256(payload.encode()).hexdigest()}"

    def _remember_selected_server(self, selection_cache_key: str | None, server_name: str) -> None:
        self._last_selected_server = server_name
        if not selection_cache_key:
            return
        selections = safe_cache_get(self._shared_component_cache, "mcp_selected_servers", {})
        if not isinstance(selections, dict):
            selections = {}
        while len(selections) >= self.SHARED_SELECTIONS_CACHE_MAX_ENTRIES and selection_cache_key not in selections:
            selections.pop(next(iter(selections)))
        selections[selection_cache_key] = server_name
        safe_cache_set(self._shared_component_cache, "mcp_selected_servers", selections)

    def _mcp_cache_user_id(self) -> str | None:
        """Return the authenticated user id without requiring a fully attached graph.

        Components are also instantiated without a vertex while the UI builds component
        metadata. Accessing ``self.user_id`` in that state raises, so inspect the backing
        fields directly and fail closed by returning ``None`` when no authenticated scope
        is available.
        """
        user_id = getattr(self, "_user_id", None)
        if not user_id:
            graph = getattr(getattr(self, "_vertex", None), "graph", None)
            user_id = getattr(graph, "user_id", None)
        return str(user_id) if user_id else None

    def _build_tool_output(self) -> Output:
        # Do not cache Toolset output. This is separate from the MCP "Use Cached Server" (use_cache)
        # toggle: Langflow's Output.cache defaults to True and was memoizing the first to_toolkit()
        # result, so per-request tweaks/headers never refreshed bound tools even when use_cache=False.
        return Output(
            name=TOOL_OUTPUT_NAME,
            display_name=TOOL_OUTPUT_DISPLAY_NAME,
            method="to_toolkit",
            types=["Tool"],
            cache=False,
        )

    def map_outputs(self) -> None:
        """Override the persisted ``component_as_tool`` cache flag from saved flow JSON.

        ``_build_tool_output`` already returns the output with ``cache=False``, but the
        flow JSON for existing flows often stores ``cache: true`` for ``component_as_tool``
        and that persisted value wins over the declaration. Forcing ``cache=False`` here
        guarantees saved flows also bypass Output memoization and get a fresh tool list
        on every run.
        """
        super().map_outputs()
        if TOOL_OUTPUT_NAME in self._outputs_map:
            self._outputs_map[TOOL_OUTPUT_NAME].cache = False

    default_keys: list[str] = [
        "code",
        "_type",
        "tool_mode",
        "tools_metadata",
        "tool_placeholder",
        "mcp_server",
        "tool",
        "use_cache",
        "verify_ssl",
        "headers",
        "tool_execution_timeout",
    ]

    display_name = "MCP Tools"
    description = "Connect to an MCP server to use its tools."
    documentation: str = "https://docs.langflow.org/mcp-tools"
    icon = "Mcp"
    name = "MCPTools"

    inputs = [
        McpInput(
            name="mcp_server",
            display_name="MCP Server",
            info="Select the MCP Server that will be used by this component",
            real_time_refresh=True,
        ),
        BoolInput(
            name="use_cache",
            display_name="Use Cached Server",
            info=(
                "Enable caching of MCP Server and tools to improve performance. "
                "Disable to always fetch fresh tools and server updates."
            ),
            value=False,
            advanced=True,
        ),
        BoolInput(
            name="verify_ssl",
            display_name="Verify SSL Certificate",
            info=(
                "Enable SSL certificate verification for HTTPS connections. "
                "Disable only for development/testing with self-signed certificates."
            ),
            value=True,
            advanced=True,
        ),
        DictInput(
            name="headers",
            display_name="Headers",
            info=(
                "HTTP headers to include with MCP server requests. "
                "Useful for authentication (e.g., Authorization header). "
                "These headers override any headers configured in the MCP server settings."
            ),
            advanced=True,
            is_list=True,
        ),
        FloatInput(
            name="tool_execution_timeout",
            display_name="Tool Execution Timeout (seconds)",
            info=(
                "Maximum time to wait for tool execution before timing out. "
                "Supports decimal values for sub-second timeouts (e.g., 0.01 for 10ms). "
                "Set to 0 to use the system-configured MCP timeout."
            ),
            value=0.0,
            range_spec={"min": 0.0, "max": 3600.0, "step": 0.01},
            real_time_refresh=True,
            advanced=True,
        ),
        DropdownInput(
            name="tool",
            display_name="Tool",
            options=[],
            value="",
            info="Select the tool to execute",
            show=False,
            required=True,
            real_time_refresh=True,
            refresh_button=True,
        ),
        MessageTextInput(
            name="tool_placeholder",
            display_name="Tool Placeholder",
            info="Placeholder for the tool",
            value="",
            show=False,
            # Tool Mode is a capability of the component, not of the selected
            # server. Advertising it up front keeps the toolbar from waiting
            # for the MCP server's tool-discovery request to finish.
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(display_name="Response", name="response", method="build_output"),
    ]

    async def _validate_schema_inputs(self, tool_obj) -> list[InputTypes]:
        """Validate and process schema inputs for a tool."""
        try:
            if not tool_obj or not hasattr(tool_obj, "args_schema"):
                msg = "Invalid tool object or missing input schema"
                raise ValueError(msg)

            input_schema = tool_obj.args_schema
            if not input_schema:
                msg = f"Empty input schema for tool '{tool_obj.name}'"
                raise ValueError(msg)

            schema_inputs = schema_to_langflow_inputs(input_schema)
            if not schema_inputs:
                msg = f"No input parameters defined for tool '{tool_obj.name}'"
                await logger.awarning(msg)
                return []

        except Exception as e:
            msg = f"Error validating schema inputs: {e!s}"
            await logger.aexception(msg)
            raise ValueError(msg) from e
        else:
            return schema_inputs

    async def _ensure_cached_mcp_stdio_access(self, server_config: dict) -> None:
        """Reapply the current stdio policy before returning cached tools."""
        try:
            from langflow.api.v2.mcp import ensure_mcp_stdio_access
            from langflow.services.database.models.user.crud import get_user_by_id

            from lfx.services.deps import get_settings_service
        except ModuleNotFoundError as e:
            missing_module = e.name or ""
            if missing_module != "langflow" and not missing_module.startswith("langflow."):
                raise
            return

        async with session_scope() as db:
            if not self.user_id:
                msg = "User ID is required for fetching MCP tools."
                raise ValueError(msg)
            current_user = await get_user_by_id(db, self.user_id)

        ensure_mcp_stdio_access(server_config, current_user, get_settings_service().settings)

    async def _account_bound_variables(self) -> dict[str, str] | None:
        """Resolve current account policy before any credential-bearing tool cache."""
        try:
            from lfx.services.deps import get_variable_service

            variable_service = get_variable_service()
            resolve_bound = getattr(type(variable_service), "get_account_bound_variables", None)
            policy_enabled = getattr(variable_service, "account_bound_variables_enabled", lambda: True)
            if resolve_bound is not None and policy_enabled():
                async with session_scope() as db:
                    return await resolve_bound(variable_service, user_id=self.user_id, session=db)
        except RuntimeVariableError:
            raise
        except Exception as exc:
            msg = f"Error updating tool list: {exc!s}"
            raise ValueError(msg) from exc
        return None

    @staticmethod
    def _normalize_mcp_server_value(mcp_server: Any) -> tuple[str | None, dict | None]:
        if isinstance(mcp_server, dict):
            server_name = mcp_server.get("name")
            server_config = mcp_server.get("config")
        elif mcp_server is None or isinstance(mcp_server, str):
            server_name = mcp_server
            server_config = None
        else:
            msg = "MCP server must be a name or an object with a name and optional config."
            raise ValueError(msg)

        if server_name is not None and not isinstance(server_name, str):
            msg = "MCP server name must be a string."
            raise ValueError(msg)
        if server_config is not None and not isinstance(server_config, dict):
            msg = "MCP server config must be an object."
            raise ValueError(msg)
        return server_name, server_config

    async def update_tool_list(self, mcp_server_value=None):
        """Resolve account variables and refresh the selected server's available tools."""
        # Accepts mcp_server_value as dict {name, config} or uses self.mcp_server
        mcp_server = mcp_server_value if mcp_server_value is not None else getattr(self, "mcp_server", None)
        server_name, server_config_from_value = self._normalize_mcp_server_value(mcp_server)
        if not server_name:
            self.tools = []
            await logger.adebug("MCP update_tool_list: empty server_name, clearing tools")
            return [], {"name": server_name, "config": server_config_from_value}

        servers_cache_key = self._mcp_servers_cache_key(server_name, server_config_from_value)

        # Account-bound credentials and approvals can change between invocations.
        # Resolve before either cache hit, and do not retain tools whose clients
        # captured a previous credential snapshot.
        bound_variables = await self._account_bound_variables()

        # Shared reuse requires both an authenticated user and a session.
        use_cache = getattr(self, "use_cache", False) and bound_variables is None
        use_shared_cache = use_cache and bool(servers_cache_key) and self._mcp_cache_user_id() is not None
        header_keys = sorted(self._normalized_headers_for_cache().keys())
        await logger.adebug(
            "MCP update_tool_list: start server=%r use_cache=%s use_shared_cache=%s header_keys=%s",
            server_name,
            use_cache,
            use_shared_cache,
            header_keys,
        )

        async with self._update_tool_list_lock:
            # Use shared cache if available and caching is enabled
            cached = None
            if use_shared_cache:
                servers_cache = safe_cache_get(self._shared_component_cache, "servers", {})
                cached = servers_cache.get(servers_cache_key) if isinstance(servers_cache, dict) else None
                # Older cache entries may retain clients bound to deleted variables.
                if isinstance(cached, dict) and config_uses_global_variables(cached.get("config")):
                    cached = None

            if cached is not None:
                try:
                    tools_from_cache = cached["tools"]
                    server_config_from_value = cached["config"]
                except (TypeError, KeyError, AttributeError) as e:
                    # Handle corrupted cache data by clearing it and continuing to fetch fresh tools
                    msg = f"Unable to use cached data for MCP Server{server_name}: {e}"
                    await logger.awarning(msg)
                    # Clear the corrupted cache entry
                    current_servers_cache = safe_cache_get(self._shared_component_cache, "servers", {})
                    if isinstance(current_servers_cache, dict) and servers_cache_key in current_servers_cache:
                        current_servers_cache.pop(servers_cache_key)
                        safe_cache_set(self._shared_component_cache, "servers", current_servers_cache)
                else:
                    try:
                        await self._ensure_cached_mcp_stdio_access(server_config_from_value)
                    except Exception as e:
                        msg = f"Error updating tool list: {e!s}"
                        await logger.aexception(msg)
                        raise ValueError(msg) from e
                    else:
                        self.tools = tools_from_cache
                        self.tool_names = [t.name for t in self.tools if hasattr(t, "name")]
                        self._tool_cache = cached["tool_cache"]
                        await logger.adebug(
                            "MCP update_tool_list: shared_servers_cache HIT count=%d server=%r",
                            len(self.tools),
                            server_name,
                        )
                        return self.tools, {"name": server_name, "config": server_config_from_value}

            try:
                # Try to fetch from database first to ensure we have the latest config.
                # This ensures database updates (like editing a server) take effect.
                # When running in LFX standalone mode the full Langflow package and
                # database may not be available — in that case we skip the DB lookup
                # and fall back to the config embedded in the flow (server_config_from_value).
                server_config_from_db = None
                allows_variable_resolution = False
                current_user = None
                settings_service = None
                ensure_mcp_stdio_access = None
                try:
                    from langflow.api.v2.mcp import ensure_mcp_stdio_access, get_server_for_execution
                    from langflow.services.database.models.user.crud import get_user_by_id

                    from lfx.services.deps import get_settings_service
                except ModuleNotFoundError as e:
                    # Deliberately `except ModuleNotFoundError` (not `except ImportError`): a
                    # plain ImportError here means a required symbol is missing
                    # from an installed Langflow — a real API break that should NOT be
                    # swallowed as "standalone mode". ModuleNotFoundError alone covers the
                    # "Langflow absent" case.
                    #
                    # Even within ModuleNotFoundError, only treat this as LFX standalone mode
                    # when one of the target Langflow modules is itself missing. Transitive
                    # ModuleNotFoundError (e.g. a dependency like sqlmodel failing to import
                    # inside langflow.*) indicates a real bug in the full Langflow stack and
                    # must surface — otherwise we would silently use a stale flow-embedded
                    # config when DB config should have taken precedence.
                    missing_module = e.name or ""
                    is_langflow_standalone = missing_module == "langflow" or missing_module.startswith("langflow.")
                    if not is_langflow_standalone:
                        raise
                    await logger.ainfo(
                        "Langflow package not available; using MCP server config from flow value (LFX standalone mode)."
                    )
                else:
                    async with session_scope() as db:
                        if not self.user_id:
                            msg = "User ID is required for fetching MCP tools."
                            raise ValueError(msg)
                        current_user = await get_user_by_id(db, self.user_id)
                        settings_service = get_settings_service()

                        # Try to get server config from DB/API
                        server_config_from_db, allows_variable_resolution = await get_server_for_execution(
                            server_name, current_user, db
                        )

                # Resolve config with proper precedence: DB takes priority, falls back to value
                server_config = resolve_mcp_config(
                    server_name=server_name,
                    server_config_from_value=server_config_from_value,
                    server_config_from_db=server_config_from_db,
                )

                if not server_config:
                    self.tools = []
                    await logger.awarning(
                        "MCP update_tool_list: no server_config after resolve server=%r",
                        server_name,
                    )
                    msg = (
                        f"MCP server '{server_name}' is not configured. "
                        "Add a server with this name in Settings > MCP Servers before running this flow."
                    )
                    raise ValueError(msg)

                # Keep the embedded config used to compute the cache key unchanged.
                server_config = server_config.copy()

                # The REST API applies this policy when a stdio server is registered,
                # but imported flows can carry the same process-spawning config in the
                # MCP component value. Reapply the policy to the resolved config at the
                # component boundary before update_tools reaches the subprocess client.
                if ensure_mcp_stdio_access is not None and current_user is not None and settings_service is not None:
                    ensure_mcp_stdio_access(server_config, current_user, settings_service.settings)

                # Add verify_ssl option to server config if not present
                if "verify_ssl" not in server_config:
                    verify_ssl = getattr(self, "verify_ssl", True)
                    server_config["verify_ssl"] = verify_ssl

                # Merge headers from component input with server config headers
                # Component headers take precedence over server config headers
                #
                # The merge goes into ``discovery_config`` only. ``server_config`` is returned
                # for write-back to ``mcp_server.value`` (and may be that inline config itself),
                # so merging into it would save the override into the flow and keep it there
                # after the component header is cleared.
                discovery_config = server_config
                component_headers = getattr(self, "headers", None) or []
                if component_headers:
                    # Convert list of {"key": k, "value": v} to dict
                    component_headers_dict = {}
                    if isinstance(component_headers, list):
                        for item in component_headers:
                            if isinstance(item, dict) and "key" in item and "value" in item:
                                component_headers_dict[item["key"]] = item["value"]
                    elif isinstance(component_headers, dict):
                        component_headers_dict = component_headers

                    if component_headers_dict:
                        existing_headers = server_config.get("headers", {}) or {}
                        # Ensure existing_headers is a dict (convert from list if needed)
                        if isinstance(existing_headers, list):
                            existing_dict = {}
                            for item in existing_headers:
                                if isinstance(item, dict) and "key" in item and "value" in item:
                                    existing_dict[item["key"]] = item["value"]
                            existing_headers = existing_dict
                        merged_headers = {**existing_headers, **component_headers_dict}
                        discovery_config = {**server_config, "headers": merged_headers}
                # Get request_variables from graph context for global variable resolution
                request_variables = None
                end_user_id = None
                if hasattr(self, "graph") and self.graph:
                    if hasattr(self.graph, "context"):
                        request_variables = self.graph.context.get("request_variables")
                    # Serving-plane end-user id (set by the entry-point scoping); forwarded only
                    # to allowlisted internal MCP targets by update_tools (fail-closed).
                    end_user_id = getattr(self.graph, "end_user_id", None)

                # A flow may choose a server or carry its own connection settings.
                # An unmanaged account resolves its variables only for servers saved through
                # the server manager. A deployment policy already limits a bound account to
                # the variables approved for it, so the config its flow carries resolves
                # from that approved set. A server that a tweak supplied is not the one the
                # deploy approved, so it does not.
                set_by_tweak = isinstance(mcp_server, dict) and MCP_SERVER_SET_BY_TWEAK in mcp_server
                allows_variable_resolution = allows_variable_resolution or (
                    bound_variables is not None and not set_by_tweak
                )
                db_variables = bound_variables if allows_variable_resolution else None
                if (
                    allows_variable_resolution
                    and bound_variables is None
                    and config_uses_global_variables(discovery_config)
                ):
                    try:
                        from lfx.services.deps import get_variable_service

                        variable_service = get_variable_service()
                        # ``get_all_decrypted_variables`` is DB-service-only; the minimal
                        # lfx VariableService (now registered by ``lfx serve``) lacks it, so
                        # skip cleanly rather than raising into the broad except below.
                        if variable_service and hasattr(variable_service, "get_all_decrypted_variables"):
                            async with session_scope() as db:
                                db_variables = await variable_service.get_all_decrypted_variables(
                                    user_id=self.user_id, session=db
                                )
                    except RuntimeVariableError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        await logger.awarning("Failed to load global variables for MCP component", exc_info=e)

                # A bound account never takes per-request overrides. On other accounts they
                # reach headers on managed servers only.
                if not allows_variable_resolution:
                    request_variables = None
                elif bound_variables is not None:
                    request_variables = db_variables
                else:
                    request_variables = {**(db_variables or {}), **(request_variables or {})} or None

                await logger.adebug(
                    "MCP update_tool_list: calling update_tools server=%r mode_headers=%s",
                    server_name,
                    sorted((discovery_config.get("headers") or {}).keys())
                    if isinstance(discovery_config.get("headers"), dict)
                    else "list-or-empty",
                )

                timeout = self._normalize_tool_execution_timeout()

                # Cached tools hold their original client. A later discovery can change
                # connection parameters, so give each discovered tool list its own clients.
                if self._discovery_clients_used:
                    self._initialize_mcp_clients()
                self._discovery_clients_used = True
                if servers_cache_key:
                    self.stdio_client.set_session_context(servers_cache_key)
                    self.streamable_http_client.set_session_context(servers_cache_key)

                _, tool_list, tool_cache = await update_tools(
                    server_name=server_name,
                    server_config=discovery_config,
                    mcp_stdio_client=self.stdio_client,
                    mcp_streamable_http_client=self.streamable_http_client,
                    request_variables=request_variables,
                    url_variables=db_variables,
                    strict_variables=bound_variables is not None,
                    tool_execution_timeout=timeout,
                    current_user_id=self.user_id,
                    end_user_id=end_user_id,
                )

                self.tool_names = [tool.name for tool in tool_list if hasattr(tool, "name")]
                self._tool_cache = tool_cache
                self.tools = tool_list

                await logger.adebug(
                    "MCP update_tool_list: fetched from MCP count=%d server=%r",
                    len(tool_list),
                    server_name,
                )

                # Cache the result only if caching is enabled. The entry keeps ``server_config``
                # (no component header overrides) because a cache hit returns it for write-back.
                if use_shared_cache and not config_uses_global_variables(discovery_config):
                    cache_data = {
                        "tools": tool_list,
                        "tool_names": self.tool_names,
                        "tool_cache": tool_cache,
                        "config": server_config,
                    }

                    # Safely update the servers cache with bounded size (FIFO eviction).
                    current_servers_cache = safe_cache_get(self._shared_component_cache, "servers", {})
                    if isinstance(current_servers_cache, dict):
                        # Drop the oldest entry when a new scope would exceed the limit.
                        max_entries = self.SHARED_SERVERS_CACHE_MAX_ENTRIES
                        while (
                            len(current_servers_cache) >= max_entries and servers_cache_key not in current_servers_cache
                        ):
                            oldest_key = next(iter(current_servers_cache))
                            current_servers_cache.pop(oldest_key, None)
                        current_servers_cache[servers_cache_key] = cache_data
                        safe_cache_set(self._shared_component_cache, "servers", current_servers_cache)
                        await logger.adebug(
                            "MCP update_tool_list: wrote shared_servers_cache server=%r size=%d",
                            server_name,
                            len(current_servers_cache),
                        )

            except RuntimeVariableError:
                raise
            except (TimeoutError, asyncio.TimeoutError) as e:
                msg = (
                    f"Timeout updating tool list: {e!s}. "
                    "Raise ``LANGFLOW_MCP_SERVER_TIMEOUT`` for the deployment if the MCP "
                    "server legitimately needs more time to respond."
                )
                await logger.aexception(msg)
                raise TimeoutError(msg) from e
            except Exception as e:
                msg = f"Error updating tool list: {e!s}"
                await logger.aexception(msg)
                raise ValueError(msg) from e
            else:
                return tool_list, {"name": server_name, "config": server_config}

    async def update_build_config(self, build_config: dict, field_value: str, field_name: str | None = None) -> dict:
        """Toggle the visibility of connection-specific fields based on the selected mode."""
        normalized_server_name = None
        server_config_from_value = None
        if field_name == "mcp_server":
            normalized_server_name, server_config_from_value = self._normalize_mcp_server_value(field_value)
        try:
            is_refresh = bool(build_config.get("is_refresh", False))
            if field_name == "tool":
                try:
                    # Always refresh tools when cache is disabled, or when tools list is empty
                    # This ensures database edits are reflected immediately when cache is disabled
                    use_cache = getattr(self, "use_cache", False)
                    if is_refresh:
                        self.tools = []
                    if is_refresh or len(self.tools) == 0 or not use_cache:
                        try:
                            self.tools, build_config["mcp_server"]["value"] = await self.update_tool_list()
                            build_config["tool"]["options"] = [tool.name for tool in self.tools]
                            build_config["tool"]["placeholder"] = "Select a tool"
                        except (TimeoutError, asyncio.TimeoutError) as e:
                            msg = f"Timeout updating tool list: {e!s}"
                            await logger.aexception(msg)
                            if not build_config["tools_metadata"]["show"]:
                                build_config["tool"]["show"] = True
                                build_config["tool"]["options"] = []
                                build_config["tool"]["value"] = ""
                                build_config["tool"]["placeholder"] = msg
                            else:
                                build_config["tool"]["show"] = False
                        except ValueError as e:
                            msg = f"Error updating tool list: {e!s}"
                            await logger.aexception(msg)
                            if not build_config["tools_metadata"]["show"]:
                                build_config["tool"]["show"] = True
                                build_config["tool"]["options"] = []
                                build_config["tool"]["value"] = ""
                                build_config["tool"]["placeholder"] = msg
                            else:
                                build_config["tool"]["show"] = False

                    if field_value == "":
                        return build_config
                    tool_obj = None
                    for tool in self.tools:
                        if tool.name == field_value:
                            tool_obj = tool
                            break
                    if tool_obj is None:
                        msg = f"Tool {field_value} not found in available tools: {self.tools}"
                        await logger.awarning(msg)
                        return build_config
                    await self._update_tool_config(build_config, field_value)
                except Exception as e:
                    build_config["tool"]["options"] = []
                    msg = f"Failed to update tools: {e!s}"
                    raise ValueError(msg) from e
                else:
                    return build_config
            elif field_name == "mcp_server":
                if not field_value:
                    build_config["tool"]["show"] = False
                    build_config["tool"]["options"] = []
                    build_config["tool"]["value"] = ""
                    build_config["tool"]["placeholder"] = ""
                    build_config["tool_placeholder"]["tool_mode"] = True
                    self.remove_non_default_keys(build_config)
                    return build_config

                build_config["tool_placeholder"]["tool_mode"] = True

                current_server_name = normalized_server_name
                previous_server_context = build_config.get("_frontend_node_previous_mcp_server")
                has_previous_server = isinstance(previous_server_context, dict) and "value" in previous_server_context
                build_config_server_value = (
                    previous_server_context["value"]
                    if has_previous_server
                    else build_config.get("mcp_server", {}).get("value")
                )
                build_config_server_name = (
                    build_config_server_value.get("name")
                    if isinstance(build_config_server_value, dict)
                    else build_config_server_value
                )
                servers_cache_key_ui = self._mcp_servers_cache_key(current_server_name or "", server_config_from_value)
                selection_cache_key = self._mcp_selected_server_cache_key(build_config)
                selections = safe_cache_get(self._shared_component_cache, "mcp_selected_servers", {})
                _last_selected_server = self._last_selected_server or ""
                if selection_cache_key:
                    _last_selected_server = (
                        selections.get(selection_cache_key, "") if isinstance(selections, dict) else ""
                    )
                # Only treat as a server change if there was a previous server selection.
                # Cold cache (_last_selected_server="") on initial flow load is NOT a server change —
                # the user didn't switch anything, the backend just hasn't seen this component yet.
                server_changed = bool(
                    (not has_previous_server and _last_selected_server and current_server_name != _last_selected_server)
                    or (build_config_server_name and current_server_name != build_config_server_name)
                )

                # Determine if "Tool Mode" is active by checking if the tool dropdown is hidden.
                is_in_tool_mode = build_config["tools_metadata"]["show"]

                # Get use_cache setting to determine if we should use cached data
                use_cache = getattr(self, "use_cache", False)
                has_shared_cache_scope = bool(servers_cache_key_ui) and self._mcp_cache_user_id() is not None
                use_shared_cache = use_cache and has_shared_cache_scope

                # Fast path: if server didn't change and we already have options, keep them as-is
                # BUT only if caching is enabled, we're in tool mode, or it's the initial load
                existing_options = build_config.get("tool", {}).get("options") or []
                if not is_refresh and not server_changed and existing_options:
                    # In non-tool mode with cache disabled, skip the fast path to force refresh
                    # BUT on initial load (cold cache), always preserve saved options from the flow
                    if not is_in_tool_mode and not use_cache and _last_selected_server:
                        pass  # Continue to refresh logic below (user-initiated with cache disabled)
                    else:
                        if not is_in_tool_mode:
                            build_config["tool"]["show"] = True
                        self._remember_selected_server(selection_cache_key, current_server_name)
                        return build_config

                # To avoid unnecessary updates, only proceed if the server has actually changed
                # OR if caching is disabled (to force refresh in non-tool mode)
                if (
                    not is_refresh
                    and (_last_selected_server in (current_server_name, ""))
                    and build_config["tool"]["show"]
                    and use_shared_cache
                ):
                    if current_server_name:
                        servers_cache = safe_cache_get(self._shared_component_cache, "servers", {})
                        if isinstance(servers_cache, dict):
                            cached = servers_cache.get(servers_cache_key_ui)
                            if cached is not None and cached.get("tool_names"):
                                cached_tools = cached["tool_names"]
                                current_tools = build_config["tool"]["options"]
                                if current_tools == cached_tools:
                                    return build_config
                    else:
                        return build_config
                self._remember_selected_server(selection_cache_key, current_server_name)

                # When cache is disabled, clear any cached data for this server
                # This ensures we always fetch fresh data from the database
                if (is_refresh or not use_cache) and current_server_name and has_shared_cache_scope:
                    servers_cache = safe_cache_get(self._shared_component_cache, "servers", {})
                    if isinstance(servers_cache, dict) and servers_cache_key_ui in servers_cache:
                        servers_cache.pop(servers_cache_key_ui)
                        safe_cache_set(self._shared_component_cache, "servers", servers_cache)

                # Check if tools are already cached for this server before clearing
                cached_tools = None
                if current_server_name and use_shared_cache and not is_refresh:
                    servers_cache = safe_cache_get(self._shared_component_cache, "servers", {})
                    if isinstance(servers_cache, dict):
                        cached = servers_cache.get(servers_cache_key_ui)
                        if cached is not None:
                            try:
                                cached_tools = cached["tools"]
                                self.tools = cached_tools
                                self.tool_names = cached["tool_names"]
                                self._tool_cache = cached["tool_cache"]
                            except (TypeError, KeyError, AttributeError) as e:
                                # Handle corrupted cache data by ignoring it
                                msg = f"Unable to use cached data for MCP Server,{current_server_name}: {e}"
                                await logger.awarning(msg)
                                cached_tools = None

                # Clear tools when cache is disabled OR when we don't have cached tools
                # This ensures fresh tools are fetched after database edits
                if is_refresh or not cached_tools or not use_cache:
                    self.tools = []  # Clear previous tools to force refresh

                selected_tool = build_config.get("tool", {}).get("value")
                previous_inputs = {
                    key: value.copy()
                    for key, value in build_config.items()
                    if key not in self.default_keys and isinstance(value, dict)
                }

                # Clear previous tool inputs if:
                # 1. Server actually changed
                # 2. Cache is disabled (meaning tool list will be refreshed)
                if is_refresh or server_changed or not use_cache:
                    self.remove_non_default_keys(build_config)

                # Only show the tool dropdown if not in tool_mode
                if not is_in_tool_mode:
                    build_config["tool"]["show"] = True
                    if cached_tools:
                        # Use cached tools to populate options immediately
                        build_config["tool"]["options"] = [tool.name for tool in cached_tools]
                        build_config["tool"]["placeholder"] = "Select a tool"
                    else:
                        # Actually fetch tools now instead of deferring to a frontend callback.
                        # The frontend has no reliable mechanism to trigger a second
                        # update_build_config call for the "tool" field after this response,
                        # so we must populate the options here.
                        try:
                            self.tools, build_config["mcp_server"]["value"] = await self.update_tool_list(
                                mcp_server_value=field_value
                            )
                            build_config["tool"]["options"] = [tool.name for tool in self.tools]
                            build_config["tool"]["placeholder"] = "Select a tool"
                        except (TimeoutError, asyncio.TimeoutError) as e:
                            msg = f"Timeout loading tools for MCP server: {e!s}"
                            await logger.aexception(msg)
                            build_config["tool"]["options"] = []
                            build_config["tool"]["placeholder"] = "Timeout on MCP server"
                        except (ValueError, ImportError, ConnectionError, OSError, RuntimeError) as e:
                            msg = f"Error loading tools for MCP server: {e!s}"
                            await logger.aexception(msg)
                            build_config["tool"]["options"] = []
                            build_config["tool"]["placeholder"] = (
                                "Error on MCP Server" if "'NoneType' object has no attribute 'id'" in msg else msg
                            )
                    # Force a value refresh only when the user genuinely switched servers.
                    # server_changed is only True for real user-initiated changes (not initial load).
                    if server_changed:
                        build_config["tool"]["value"] = uuid.uuid4()
                    elif selected_tool and any(tool.name == selected_tool for tool in self.tools):
                        await self._update_tool_config(build_config, selected_tool, previous_inputs=previous_inputs)
                else:
                    # Keep the tool dropdown hidden if in tool_mode
                    self._not_load_actions = True
                    build_config["tool"]["show"] = False

            elif field_name == "tool_mode":
                build_config["tool"]["placeholder"] = ""
                build_config["tool"]["show"] = not bool(field_value) and bool(build_config["mcp_server"])
                self.remove_non_default_keys(build_config)
                self.tool = build_config["tool"]["value"]
                if field_value:
                    self._not_load_actions = True
                else:
                    build_config["tool"]["value"] = uuid.uuid4()
                    build_config["tool"]["show"] = True
                    # Fetch tools immediately instead of showing "Loading tools..."
                    try:
                        self.tools, build_config["mcp_server"]["value"] = await self.update_tool_list()
                        build_config["tool"]["options"] = [tool.name for tool in self.tools]
                        build_config["tool"]["placeholder"] = "Select a tool"
                    except (TimeoutError, asyncio.TimeoutError) as e:
                        msg = f"Timeout loading tools when toggling tool mode: {e!s}"
                        await logger.aexception(msg)
                        build_config["tool"]["options"] = []
                        build_config["tool"]["placeholder"] = msg
                    except (ValueError, ImportError, ConnectionError, OSError, RuntimeError) as e:
                        msg = f"Error loading tools when toggling tool mode: {e!s}"
                        await logger.aexception(msg)
                        build_config["tool"]["options"] = []
                        build_config["tool"]["placeholder"] = msg
            elif field_name == "tool_execution_timeout":
                try:
                    val = float(field_value) if field_value not in (None, "") else 0.0
                except (ValueError, TypeError):
                    val = 0.0
                if val < 0:
                    build_config["tool_execution_timeout"]["placeholder"] = (
                        "⚠ Value must be ≥ 0. Negative timeouts cause immediate failures."
                    )
                    build_config["tool_execution_timeout"]["value"] = 0.0
                else:
                    build_config["tool_execution_timeout"]["placeholder"] = ""
            elif field_name == "tools_metadata":
                self._not_load_actions = False

        except Exception as e:
            msg = f"Error in update_build_config: {e!s}"
            await logger.aexception(msg)
            raise ValueError(msg) from e
        else:
            return build_config

    @staticmethod
    def _unwrap_optional_annotation(annotation: Any) -> Any:
        """Remove a single None branch from a union annotation."""
        if isinstance(annotation, UnionType):
            non_none = [item for item in get_args(annotation) if item is not type(None)]
            if len(non_none) == 1:
                return non_none[0]
            return annotation

        if get_origin(annotation) is None:
            return annotation

        non_none = [item for item in get_args(annotation) if item is not type(None)]
        if len(non_none) == 1 and len(non_none) != len(get_args(annotation)):
            return non_none[0]
        return annotation

    @classmethod
    def _is_object_like_annotation(cls, annotation: Any) -> bool:
        """Return True when the annotation represents a dict-like payload."""
        annotation = cls._unwrap_optional_annotation(annotation)
        origin = get_origin(annotation)
        if origin is dict:
            return True
        return annotation is dict or (isinstance(annotation, type) and issubclass(annotation, BaseModel))

    @classmethod
    def _should_include_tool_argument(cls, model_field: Any, value: Any) -> bool:
        """Omit blank optional values so MCP server defaults remain intact."""
        if value is None:
            return False

        if model_field.is_required():
            return True

        if isinstance(value, str) and value == "":
            return False

        return not (
            value == {} and model_field.default is None and cls._is_object_like_annotation(model_field.annotation)
        )

    @classmethod
    def _validate_tool_argument_name(cls, arg_name: str) -> None:
        if arg_name in cls.default_keys:
            msg = f"Remote tool argument '{arg_name}' conflicts with a reserved component field."
            raise ValueError(msg)

    def _build_tool_kwargs(self, args_schema: type[BaseModel]) -> dict[str, Any]:
        """Collect tool kwargs from component inputs, omitting blank optional values."""
        kwargs: dict[str, Any] = {}
        for arg_name, model_field in args_schema.model_fields.items():
            self._validate_tool_argument_name(arg_name)
            # MCP argument names come from the server and can match component methods or metadata.
            value = self._attributes.get(arg_name)
            if arg_name not in self._attributes and arg_name in self._inputs:
                value = self._inputs[arg_name].value
            if isinstance(value, Message):
                value = value.text

            if self._should_include_tool_argument(model_field, value):
                kwargs[arg_name] = value

        return kwargs

    def get_inputs_for_all_tools(self, tools: list) -> dict:
        """Get input schemas for all tools."""
        inputs = {}
        for tool in tools:
            if not tool or not hasattr(tool, "name"):
                continue
            try:
                langflow_inputs = schema_to_langflow_inputs(tool.args_schema)
                inputs[tool.name] = langflow_inputs
            except (AttributeError, ValueError, TypeError, KeyError) as e:
                msg = f"Error getting inputs for tool {getattr(tool, 'name', 'unknown')}: {e!s}"
                logger.exception(msg)
                continue
        return inputs

    def remove_non_default_keys(self, build_config: dict) -> None:
        """Remove non-default keys from the build config."""
        for key in list(build_config.keys()):
            if key not in self.default_keys:
                build_config.pop(key)

    async def _update_tool_config(
        self, build_config: dict, tool_name: str, *, previous_inputs: dict[str, dict[str, Any]] | None = None
    ) -> None:
        """Update tool configuration with proper error handling."""
        tools_refreshed = not self.tools
        server_info = None
        if tools_refreshed:
            self.tools, server_info = await self.update_tool_list()

        if not tool_name:
            if tools_refreshed:
                build_config["mcp_server"]["value"] = server_info
            return

        tool_obj = next((tool for tool in self.tools if tool.name == tool_name), None)
        if not tool_obj:
            if tools_refreshed:
                build_config["mcp_server"]["value"] = server_info
            msg = f"Tool {tool_name} not found in available tools: {self.tools}"
            self.remove_non_default_keys(build_config)
            build_config["tool"]["value"] = ""
            await logger.awarning(msg)
            return

        try:
            schema_inputs = await self._validate_schema_inputs(tool_obj)
            for schema_input in schema_inputs:
                if schema_input and hasattr(schema_input, "name"):
                    self._validate_tool_argument_name(schema_input.name)

            if tools_refreshed:
                build_config["mcp_server"]["value"] = server_info

            # Store current values before removing inputs (only for the current tool)
            current_values = {}
            for key, value in build_config.items():
                if key not in self.default_keys and isinstance(value, dict) and "value" in value:
                    current_values[key] = value["value"]

            # Remove ALL non-default keys (all previous tool inputs)
            self.remove_non_default_keys(build_config)

            self.schema_inputs = schema_inputs
            if not self.schema_inputs:
                msg = f"No input parameters to configure for tool '{tool_name}'"
                await logger.ainfo(msg)
                return

            # Add new inputs to build config for the selected tool only
            for schema_input in self.schema_inputs:
                if not schema_input or not hasattr(schema_input, "name"):
                    msg = "Invalid schema input detected, skipping"
                    await logger.awarning(msg)
                    continue

                try:
                    name = schema_input.name
                    self._validate_tool_argument_name(name)
                    input_dict = schema_input.to_dict()
                    input_dict.setdefault("value", None)
                    input_dict.setdefault("required", True)

                    build_config[name] = input_dict

                    # Preserve existing value if the parameter name exists in current_values
                    if name in current_values:
                        build_config[name]["value"] = current_values[name]
                    if previous_inputs is not None and name in previous_inputs:
                        saved_input = previous_inputs[name]
                        if "value" in saved_input:
                            build_config[name]["value"] = saved_input["value"]
                        for key in ("show", "advanced", "load_from_db"):
                            if isinstance(saved_input.get(key), bool):
                                build_config[name][key] = saved_input[key]

                except (AttributeError, KeyError, TypeError) as e:
                    msg = f"Error processing schema input {schema_input}: {e!s}"
                    await logger.aexception(msg)
                    continue
        except ValueError as e:
            msg = f"Schema validation error for tool {tool_name}: {e!s}"
            await logger.aexception(msg)
            self.schema_inputs = []
            return
        except (AttributeError, KeyError, TypeError) as e:
            msg = f"Error updating tool config: {e!s}"
            await logger.aexception(msg)
            raise ValueError(msg) from e

    async def build_output(self) -> DataFrame:
        """Build output with improved error handling and validation."""
        try:
            self.tools, _ = await self.update_tool_list()
            if self.tool != "":
                exec_tool = self._tool_cache[self.tool]
                kwargs = self._build_tool_kwargs(exec_tool.args_schema)
                unflattened_kwargs = maybe_unflatten_dict(kwargs)

                output = await exec_tool.coroutine(**unflattened_kwargs)
                if getattr(output, "isError", False):
                    # isError=True is a FAILED call; treating its content as data makes it look successful.
                    error_text = " ".join(str(item.model_dump().get("text") or "") for item in output.content).strip()
                    msg = f"MCP tool '{self.tool}' failed: {error_text or 'no error detail provided'}"
                    raise ValueError(msg)
                tool_content = []
                for item in output.content:
                    item_dict = item.model_dump()
                    item_dict = self.process_output_item(item_dict)
                    tool_content.append(item_dict)

                if isinstance(tool_content, list) and all(isinstance(x, dict) for x in tool_content):
                    return DataFrame(tool_content)
                return DataFrame(data=tool_content)
            return DataFrame(data=[{"error": "You must select a tool"}])
        except Exception as e:
            msg = f"Error in build_output: {e!s}"
            await logger.aexception(msg)
            raise ValueError(msg) from e

    def process_output_item(self, item_dict):
        """Process the output of a tool."""
        if item_dict.get("type") == "text":
            text = item_dict.get("text")
            try:
                parsed = json.loads(text)
                # Ensure we always return a dictionary for DataFrame compatibility
                if isinstance(parsed, dict):
                    return parsed
                # Wrap non-dict parsed values in a dictionary
                return {"text": text, "parsed_value": parsed, "type": "text"}  # noqa: TRY300
            except json.JSONDecodeError:
                return item_dict
        return item_dict

    async def _get_tools(self):
        """Load tools for the agent toolkit; always refresh from ``update_tool_list``.

        ``_not_load_actions`` only applies to UI build_config flows (tool dropdown). Agent
        runs must always bind the current tool list (including after header/tweak changes).

        A short-lived TTL cache (``TOOL_TTL_SECS``) skips discovery within the same session and
        caller context. Configs with headers, environment variables, or a URL that references
        variables reload them on every invocation. Each component shares up to ``TOOL_TTL_MAX_ENTRIES``
        entries with its invocation copies. "Use Cached Server" controls the separate shared server cache.
        """
        mcp_server = getattr(self, "mcp_server", None)
        srv, server_config = self._normalize_mcp_server_value(mcp_server)

        bound_variables = await self._account_bound_variables()
        has_component_headers = bool(self._normalized_headers_for_cache())
        ttl = self.TOOL_TTL_SECS if bound_variables is None and not has_component_headers else 0
        ttl_key = self._mcp_servers_cache_key(srv or "", server_config) if ttl > 0 else ""

        # TTL cache lookup + expired-entry eviction.
        if ttl > 0 and ttl_key:
            cached = self._ttl_tool_cache.get(ttl_key)
            if cached is not None:
                ts, cached_tools, cached_config = cached
                age = time.monotonic() - ts
                if age < ttl:
                    # This reuse skips ``update_tool_list``, so apply its stdio policy here.
                    try:
                        await self._ensure_cached_mcp_stdio_access(cached_config)
                    except Exception as e:
                        self._ttl_tool_cache.pop(ttl_key, None)
                        msg = f"Error updating tool list: {e!s}"
                        await logger.aexception(msg)
                        raise ValueError(msg) from e
                    await logger.adebug(
                        "MCP _get_tools: TTL cache hit count=%d age=%.1fs server=%r",
                        len(cached_tools),
                        age,
                        srv,
                    )
                    return cached_tools
                # Stale — drop it so the size check below stays tight.
                self._ttl_tool_cache.pop(ttl_key, None)

        await logger.adebug("MCP _get_tools: fetching tool list server=%r", srv)
        tools, server_info = await self.update_tool_list(mcp_server)
        await logger.adebug("MCP _get_tools: fetched %d tools server=%r", len(tools), srv)

        # TTL cache store with bounded size (FIFO eviction of the oldest entry).
        if ttl > 0 and ttl_key and tools and not config_uses_global_variables(server_info.get("config")):
            if len(self._ttl_tool_cache) >= self.TOOL_TTL_MAX_ENTRIES:
                # dict preserves insertion order — pop the oldest entry.
                oldest_key = next(iter(self._ttl_tool_cache))
                self._ttl_tool_cache.pop(oldest_key, None)
            self._ttl_tool_cache[ttl_key] = (time.monotonic(), tools, server_info.get("config") or {})

        return tools
