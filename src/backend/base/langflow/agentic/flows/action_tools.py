"""Assistant tools for actions the person approves: a new flow, a version restore, an API key, a schedule.

Each tool validates the request and proposes it; the person approves it in a
card, and the click runs it through the REST API. Headless runs have no card,
so these tools refuse there.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from lfx.custom import Component
from lfx.graph.flow_builder.builder import build_flow_from_spec
from lfx.io import IntInput, MessageTextInput, MultilineInput, Output
from lfx.mcp.flow_builder_tools import should_apply_edits_live
from lfx.mcp.flow_builder_tools._state import _current_flow_id_var, _load_registry_user_aware
from lfx.mcp.flow_builder_tools.mutate_tools import _model_providers_in_flow, _require_allowed_model_providers
from lfx.mcp.flow_builder_tools.run_tools import _find_orphan_nodes
from lfx.schema import Data
from lfx.services.model_provider_policy import ModelProviderPolicyError

from langflow.agentic.services.action_events import propose_action, refuse_action

_HEADLESS = "This action needs the person to approve it in the Langflow UI, which this run does not have."
_MAX_NAME = 255
_MIN_KEY_DAYS = 1
_MAX_KEY_DAYS = 365
_KEY_NAME_PREFIX = "langflow-assistant"


def _error(message: str) -> Data:
    return Data(data={"error": message, "text": message})


def _turned_down(message: str) -> Data:
    """A request the tool cannot carry out as asked: the model explains why instead of retrying."""
    refuse_action()
    return _error(message)


def _done(text: str, **extra: Any) -> Data:
    return Data(data={"text": text, **extra})


def _nodes_with_replaced_code(flow: dict[str, Any], registry: dict[str, dict]) -> list[str]:
    """Nodes whose code differs from their component's: the card cannot show code, so it must be the stock code."""
    replaced = []
    for node in flow.get("data", {}).get("nodes", []):
        data = node.get("data") or {}
        code = ((data.get("node") or {}).get("template") or {}).get("code")
        stock = ((registry.get(data.get("type")) or {}).get("template") or {}).get("code")
        if isinstance(code, dict) and code.get("value") != (stock or {}).get("value"):
            replaced.append(str(data.get("id") or data.get("type")))
    return replaced


class ProposeNewFlow(Component):
    display_name = "Propose New Flow"
    description = (
        "Propose a NEW flow, separate from the open canvas, built from a spec (same format as build_flow). "
        "The person creates it by approving a card; the open flow is not changed. Use only when the person "
        "asks for a new or separate flow."
    )
    icon = "FilePlus"
    name = "ProposeNewFlow"

    inputs = [
        MessageTextInput(name="new_flow_name", display_name="Flow Name", required=True, tool_mode=True),
        MultilineInput(
            name="spec", display_name="Spec", info="Flow spec: nodes, edges, config.", required=True, tool_mode=True
        ),
        MessageTextInput(name="new_flow_description", display_name="Description", tool_mode=True),
    ]
    outputs = [Output(name="proposal", display_name="Proposal", method="propose_new_flow")]

    def propose_new_flow(self) -> Data:
        if should_apply_edits_live():
            return _error(_HEADLESS)
        name = (self.new_flow_name or "").strip()
        if not name or len(name) > _MAX_NAME:
            return _error(f"new_flow_name must be 1-{_MAX_NAME} characters")
        registry = _load_registry_user_aware()
        result = build_flow_from_spec(self.spec or "", registry=registry)
        if "error" in result:
            return _error(f"Flow build failed: {result['error']}. Correct the spec and call this tool again.")
        flow = result["flow"]
        if replaced := _nodes_with_replaced_code(flow, registry):
            return _error(
                f"A proposed flow cannot change component code ({', '.join(replaced)}). "
                "Remove the code settings from the spec."
            )
        try:
            _require_allowed_model_providers(_model_providers_in_flow(flow, registry))
        except ModelProviderPolicyError as exc:
            return _error(str(exc))
        orphans = _find_orphan_nodes(flow)
        if orphans and result.get("node_count", 0) > 1:
            return _error(f"Orphan components with no edges: {orphans}. Wire or remove them, then try again.")
        node_types = sorted({(n.get("data") or {}).get("type", "") for n in flow.get("data", {}).get("nodes", [])})
        shown = propose_action(
            "create_flow",
            {
                "name": name,
                "description": (self.new_flow_description or "").strip(),
                "data": flow.get("data", {}),
                "node_types": node_types,
                "node_count": result.get("node_count"),
                "edge_count": result.get("edge_count"),
            },
        ).payload
        return _done(
            f"Proposed a new flow '{shown['name']}' ({shown['node_count']} components). The person creates it by "
            "approving the card. Do not build it on the open canvas.",
            proposed=True,
        )


class ProposeRestoreFlowVersion(Component):
    display_name = "Propose Version Restore"
    description = (
        "Propose restoring the open flow to a saved version (from list_flow_versions). The person approves it "
        "in a card; Langflow first saves the current state as a new version."
    )
    icon = "Undo2"
    name = "ProposeRestoreFlowVersion"

    inputs = [
        MessageTextInput(name="version_id", display_name="Version ID", required=True, tool_mode=True),
    ]
    outputs = [Output(name="proposal", display_name="Proposal", method="propose_restore")]

    async def propose_restore(self) -> Data:
        if should_apply_edits_live():
            return _error(_HEADLESS)
        flow_id = _current_flow_id_var.get()
        if not flow_id:
            return _error("Save the flow first: versions belong to a saved flow.")
        from lfx.mcp.server import in_http_request
        from lfx.mcp.tools._common import ToolCallError, ToolInputError, require_uuid
        from lfx.mcp.tools.versions import list_flow_versions

        if not in_http_request():
            return _error(_HEADLESS)
        try:
            version_id = require_uuid(self.version_id, "version_id")
            listing = await list_flow_versions(flow_id, limit=100)
        except (ToolInputError, ToolCallError) as exc:
            return _error(str(exc))
        except RuntimeError as exc:
            return _error(f"Listing the flow's versions failed: {exc}")
        version = next((v for v in listing["versions"] if v["version_id"] == version_id), None)
        if version is None:
            return _error(f"Version {version_id} is not a saved version of the open flow.")
        shown = propose_action(
            "restore_flow_version",
            {
                "flow_id": flow_id,
                "version_id": version_id,
                "version_number": version.get("version_number"),
                "description": version.get("description"),
            },
        ).payload
        return _done(
            f"Proposed restoring version {shown['version_number']}. The person approves it in the card.",
            proposed=True,
        )


class ProposeApiKey(Component):
    display_name = "Propose API Key"
    description = (
        "Propose creating a Langflow API key for the person, e.g. to call a flow from code. The person creates "
        "it in a card and sees it once; you never see the key. It always expires."
    )
    icon = "Key"
    name = "ProposeApiKey"

    inputs = [
        MessageTextInput(name="label", display_name="Label", info="What the key is for.", tool_mode=True),
        IntInput(
            name="expires_in_days",
            display_name="Expires In (days)",
            info="1-365, default 30.",
            value=30,
            tool_mode=True,
        ),
    ]
    outputs = [Output(name="proposal", display_name="Proposal", method="propose_api_key")]

    def propose_api_key(self) -> Data:
        if should_apply_edits_live():
            return _error(_HEADLESS)
        from lfx.mcp.tools.access import key_name

        days = 30 if self.expires_in_days is None else self.expires_in_days
        if not _MIN_KEY_DAYS <= days <= _MAX_KEY_DAYS:
            return _error(f"expires_in_days must be between {_MIN_KEY_DAYS} and {_MAX_KEY_DAYS}")
        name = key_name(self.label or "", datetime.now(timezone.utc), prefix=_KEY_NAME_PREFIX)
        shown = propose_action("create_api_key", {"name": name, "expires_in_days": days}).payload
        return _done(
            f"Proposed an API key named '{shown['name']}' that expires in {shown['expires_in_days']} days. The person "
            "creates it in the card and sees it once; you will not see it.",
            proposed=True,
        )


class ProposeSchedule(Component):
    display_name = "Propose Schedule"
    description = (
        "Propose running the open flow on its own, every N minutes or on a 5-field cron. The person turns it "
        "on in a card; it runs until they pause it in Settings > Triggers. Never add a Schedule Trigger yourself."
    )
    icon = "CalendarClock"
    name = "ProposeSchedule"

    inputs = [
        MessageTextInput(
            name="cron",
            display_name="Cron",
            info="5-field cron, e.g. '0 9 * * 1' = Mondays 09:00. Leave empty when using interval_minutes.",
            tool_mode=True,
        ),
        IntInput(
            name="interval_minutes",
            display_name="Interval (minutes)",
            info="Run every N minutes. 0 means: use cron.",
            value=0,
            tool_mode=True,
        ),
        MessageTextInput(
            name="timezone",
            display_name="Timezone",
            info="IANA name for the cron, e.g. 'America/Sao_Paulo'. Default UTC.",
            value="UTC",
            tool_mode=True,
        ),
    ]
    outputs = [Output(name="proposal", display_name="Proposal", method="propose_schedule")]

    async def propose_schedule(self) -> Data:
        if should_apply_edits_live():
            return _error(_HEADLESS)
        flow_id = _current_flow_id_var.get()
        if not flow_id:
            return _turned_down("Save the flow first: a schedule belongs to a saved flow.")
        from lfx.mcp.server import _get_flow, in_http_request
        from lfx.mcp.tools._common import FLOW_HINTS, ToolCallError, ToolInputError, call_api
        from lfx.mcp.tools.automation import _schedule_node_ids, _timing_params

        if not in_http_request():
            return _error(_HEADLESS)
        try:
            # The same checks schedule_flow runs when the person approves, so the card never shows a bad schedule.
            params = _timing_params(self.cron or "", self.interval_minutes or None, (self.timezone or "UTC").strip())
            flow = await call_api(_get_flow(flow_id), FLOW_HINTS)
        except (ToolInputError, ToolCallError) as exc:
            return _turned_down(str(exc))
        except RuntimeError as exc:
            return _turned_down(f"Reading the flow failed: {exc}")
        if _schedule_node_ids(flow):
            # Name the component as the canvas shows it; its node id means nothing to the person.
            return _turned_down(
                "This flow already has a schedule: its Schedule component on the canvas. "
                "The person changes or pauses it there, or in Settings > Triggers."
            )
        shown = propose_action(
            "schedule_flow",
            {
                "flow_id": flow_id,
                "flow_name": flow.get("name") or "",
                "cron": params.get("cron_expression", ""),
                "interval_minutes": params.get("interval_minutes"),
                "timezone": params["timezone"],
            },
        ).payload
        timing = f"every {shown['interval_minutes']} minutes" if shown["interval_minutes"] else f"cron {shown['cron']}"
        return _done(
            f"Proposed running the flow {timing} ({shown['timezone']}). The person turns it on in the card.",
            proposed=True,
        )
