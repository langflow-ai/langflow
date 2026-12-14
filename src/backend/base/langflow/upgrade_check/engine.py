"""Check every saved flow of a source database against this release, before upgrading to it.

The shared upgrade rule (``lfx.upgrade.checker``) gives each node a status. Every outdated node then
gets a dry run of the editor's Update: the node is rebuilt from this release's code and its saved
values are carried over, as the ``/api/v1/custom_component`` route does, and nothing is saved. The
rule then compares the rebuilt node with the saved one, so a node is breaking only when an update
would actually lose a connection, a value, a field, or an output.

A dry run executes component code. Python network and process-launch audit events are refused while
it runs, apart from exact local system metadata probes and the loopback connect of an event loop's
socket pair on Windows. It has a time limit, and anything it raises
is recorded on that node instead of stopping the check. This audit guard is not an OS sandbox.

Each node also gets ``runs``: what the upgraded server executes for it under the target's settings
(its saved code, the server's code, or nothing), decided by the runtime's own build checks.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import inspect
import ipaddress
import socket
import sys
import textwrap
import threading
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from lfx.custom import Component
from lfx.custom.utils import build_custom_component_template, update_rebuilt_node
from lfx.extension.loader import SLOT_EXTRA
from lfx.extension.migration import migrate_flow_payload
from lfx.extension.migration.loader import load_migration_table
from lfx.interface.components import ComponentCache
from lfx.services.catalog_policy import CatalogPolicySnapshot
from lfx.upgrade.checker import (
    breaking_reasons,
    build_registry_lookup,
    can_replace_empty_field,
    classify_node,
    iter_flow_nodes,
)
from lfx.upgrade.registry import UpgradeRegistryError
from lfx.upgrade.retired import replacement_label, retirement_lookup
from lfx.utils.flow_code import normalize_code_for_import
from lfx.utils.flow_validation import (
    CustomComponentValidationError,
    is_code_execution_component,
    prepare_flow_build_for_user_from_cache,
    validate_catalog_policy_for_flow,
)
from lfx.utils.python_repl_security import code_execution_refusal

from langflow.initial_setup.constants import STARTER_FOLDER_NAME
from langflow.upgrade_check.isolation import is_local_metadata_probe

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from types import FrameType

    from lfx.custom.schema import ComponentUpdateWarning
    from lfx.extension.migration.schema import MigrationTable
    from lfx.upgrade.checker import NodeStatus

    from langflow.upgrade_check.reader import SourceDatabase, SourceFlow
    from langflow.upgrade_check.usage import FlowUsage

DRY_RUN_SECONDS = 30.0
REGISTRY_SECONDS = 300.0

# A node in one of these states makes its flow fail.
_FAILING = frozenset({"outdated_breaking", "retired", "blocked"})
# A node with one of these reasons, and nothing failing, makes its flow warn.
_WARNING = frozenset({"customized", "could_not_verify", "build_failed"})

# Audit events of an outbound connection or a name lookup; the same names from Python 3.10 to 3.14.
_NETWORK_EVENTS = frozenset(
    {
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
        "socket.getnameinfo",
        "socket.sendto",
        "socket.sendmsg",
    }
)
_PROCESS_EVENTS = frozenset(
    {
        "subprocess.Popen",
        "os.system",
        "os.posix_spawn",
        "os.spawn",
        "os.exec",
        "os.fork",
        "os.forkpty",
        "os.startfile",
        "os.startfile/2",
        "pty.spawn",
    }
)
# Windows has no native socketpair, so socket.socketpair is a pure-Python fallback there. It
# connects a socket to a listener it just opened on the loopback address, and every asyncio event
# loop calls it for its self-pipe. That connect is local plumbing, not a network call. Patch
# releases before the 2024 socketpair fix define the fallback as socket.socketpair itself.
_SOCKETPAIR_CODES = frozenset(
    function.__code__
    for function in (getattr(socket, "_fallback_socketpair", None), socket.socketpair)
    if inspect.isfunction(function)
)
# One process-wide gate covers registry callbacks and dry runs. The command runs alone, and callbacks
# calls can come from any thread (asyncio resolves names in its executor). If the check ever runs
# inside a server (the admin page), this would also refuse the server's own calls during a dry run;
# gate per context then. Refusal stays active while a callback thread runs, including after its timeout.
_dry_run_threads: set[int] = set()
_timed_out_dry_runs: set[threading.Thread] = set()
_refused_calls: list[str] = []


class ComponentDiscoveryError(RuntimeError):
    """The complete target registry could not be discovered offline."""


def discover_offline(callback: Callable[[], dict[str, Any]], *, timeout_seconds: float | None = None) -> dict[str, Any]:
    """Bound discovery and reject partial registries after a refused network callback."""
    timeout_seconds = REGISTRY_SECONDS if timeout_seconds is None else timeout_seconds
    _install_network_guard()
    outcome: dict[str, Any] = {}
    _refused_calls.clear()

    def run() -> None:
        _dry_run_threads.add(threading.get_ident())
        try:
            outcome["registry"] = callback()
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc
        finally:
            _dry_run_threads.discard(threading.get_ident())

    worker = threading.Thread(target=run, name="upgrade-check-registry", daemon=True)
    worker.start()
    worker.join(timeout_seconds)
    if worker.is_alive():
        msg = (
            f"component discovery did not finish in {timeout_seconds:g} seconds. "
            "On a busy machine or with many installed components, rerun with a larger --discovery-timeout."
        )
        raise ComponentDiscoveryError(msg)
    if _refused_calls:
        msg = (
            "component discovery attempted a refused network or process operation, "
            "so its incomplete registry cannot be checked"
        )
        raise ComponentDiscoveryError(msg)
    if error := outcome.get("error"):
        if isinstance(error, UpgradeRegistryError):
            raise error
        msg = f"component discovery failed ({type(error).__name__})"
        raise ComponentDiscoveryError(msg) from error
    return outcome["registry"]


@dataclass(frozen=True)
class TargetSettings:
    """The upgraded server's settings that decide what a saved node runs.

    The command fills them from its flags, and the report records them. Each field is the server
    setting of the same name (``LANGFLOW_<NAME>``), so the runtime's checks read them as they are.
    """

    allow_custom_components: bool = True
    substitute_outdated_component_code: bool = True
    block_code_interpreter_components: bool = False
    custom_component_admin_only: bool = True
    allow_components_paths_override: bool = True
    components_path: tuple[str, ...] = ()

    @property
    def loaded_components_path(self) -> list[str]:
        """The custom component folders the server loads: none when custom code is blocked without an override."""
        if self.allow_custom_components or self.allow_components_paths_override:
            return list(self.components_path)
        return []


@dataclass(frozen=True)
class Target:
    """This release as the upgraded server runs it: its components, its settings, and the source's catalog rules."""

    # Every type a saved node can carry, for the upgrade rule.
    lookup: Mapping[str, dict]
    # The same components, for the runtime's own build checks.
    components: ComponentCache
    settings: TargetSettings
    catalog_policy: CatalogPolicySnapshot

    @classmethod
    def from_registry(
        cls,
        all_types: Mapping[str, Any],
        settings: TargetSettings | None = None,
        catalog_policy: CatalogPolicySnapshot | None = None,
    ) -> Target:
        """``all_types`` from ``load_upgrade_registry(settings.loaded_components_path)``.

        ``catalog_policy`` is ``source.catalog_policy().snapshot``; its ``data_error`` belongs in
        the report's errors, since the upgraded server would not start on it.
        """
        components = ComponentCache()
        components.all_types_dict, components.all_types_ready = dict(all_types), True
        return cls(
            target_lookup(all_types),
            components,
            settings or TargetSettings(),
            catalog_policy or CatalogPolicySnapshot(),
        )


@dataclass
class NodeResult:
    """A node that needs a look: anything but ``ok``, or a node the upgraded server refuses."""

    id: str
    group_path: list[str]
    type: str
    display_name: str
    status: str
    # saved_code, server_code, or refused.
    runs: str | None = None
    reasons: list[dict[str, str | None]] = field(default_factory=list)
    # Set for outdated nodes: ``result`` is keeps, loses, could_not_verify, or build_failed.
    dry_run: dict[str, Any] | None = None
    replacement: list[str] | None = None
    bundle: str | None = None


@dataclass
class FlowResult:
    """One flow, saved component, or running flow version, and its nodes that need a look."""

    id: str
    kind: str
    name: str | None
    owner: dict[str, str | None] | None
    project: dict[str, str] | None
    last_edited_at: str | None
    status: str = "ok"
    nodes: list[NodeResult] = field(default_factory=list)
    ok_nodes: int = 0
    flow_id: str | None = None
    version_number: int | None = None
    used_by: dict[str, list[str]] | None = None
    # Set when the saved data could not be read; the flow then has no nodes.
    error: str | None = None
    usage: FlowUsage | None = None

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["usage"] = self.usage.model_dump(mode="json") if self.usage else None
        return result


def check_source(source: SourceDatabase, target: Target) -> Iterator[FlowResult]:
    """Yield a result for every flow, saved component, and running flow version of ``source``.

    Iterate inside ``open_source``: the rows stream from its connection. Starter projects are
    skipped, since startup recreates them.
    """
    users = {user.id: user for user in source.users}
    projects = {project.id: {"id": project.id, "name": project.name} for project in source.projects}
    starter_projects = {
        project.id for project in source.projects if project.name == STARTER_FOLDER_NAME and project.user_id is None
    }

    def result(row, kind: str, name: str | None, folder_id: str | None, last_edited_at: str | None, **extra):
        user = users.get(row.user_id)
        owner = {"id": row.user_id, "username": user.username if user else None} if row.user_id else None
        flow = FlowResult(row.id, kind, name, owner, projects.get(folder_id), last_edited_at, **extra)
        if row.data_error:
            flow.status, flow.error = "warn", row.data_error
            return flow
        is_superuser = bool(user and user.is_superuser)
        try:
            flow.nodes, flow.ok_nodes = check_nodes(
                row.data or {}, target, user_id=row.user_id, is_superuser=is_superuser
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            flow.status, flow.error = "warn", f"flow data could not be checked: {_short(exc)}"
            return flow
        flow.status = flow_status(flow.nodes)
        return flow

    # Flow id to (name, project id), for the versions; starter flows map to None.
    flows: dict[str, tuple[str, str | None] | None] = {}
    for row in source.flows():
        if row.folder_id in starter_projects:
            flows[row.id] = None
            continue
        flows[row.id] = (row.name, row.folder_id)
        yield result(row, "component" if _is_component(row) else "flow", row.name, row.folder_id, row.updated_at)
    for row in source.flow_versions():
        if row.flow_id in flows and flows[row.flow_id] is None:
            continue
        name, folder_id = flows.get(row.flow_id) or (None, None)
        used_by = {"deployments": list(row.attached_to_deployments), "triggers": list(row.pinned_by_triggers)}
        yield result(
            row,
            "flow_version",
            name,
            folder_id,
            row.created_at,
            flow_id=row.flow_id,
            version_number=row.version_number,
            used_by=used_by,
        )


def target_lookup(all_types: Mapping[str, Any]) -> dict[str, dict]:
    """Index this release's components by every type a saved node can carry.

    On top of the aliases ``build_registry_lookup`` keeps, a legacy type that the extension migration
    table rewrites when a flow loads finds the component it is rewritten to, when that is installed.
    """
    lookup = build_registry_lookup(all_types)
    # Retirement guidance must survive removal of an optional bundle. These entries are only
    # for reporting: Target.components still contains exactly what the runtime can discover.
    for component_type, entry in retirement_lookup().items():
        lookup.setdefault(component_type, entry)
    for entry in _migration_table().entries:
        if entry.target in lookup:
            lookup.setdefault(entry.legacy_value, lookup[entry.target])
    return lookup


def check_nodes(
    flow_data: dict, target: Target, *, user_id: str | None = None, is_superuser: bool = False
) -> tuple[list[NodeResult], int]:
    """Check every node of ``flow_data``, groups included, against ``target``.

    Returns the nodes that need a look (not ok, or refused) and the number of the others. The
    owner, ``user_id``, owns the dry runs, and ``is_superuser`` decides admin-only rules.
    """
    _install_network_guard()
    flow_data = normalize_code_for_import(flow_data)
    nodes: list[NodeResult] = []
    ok_nodes = 0
    for node, connected_fields, group_path in iter_flow_nodes(flow_data.get("nodes", []), flow_data.get("edges")):
        status = classify_node(node, target.lookup, connected_fields)
        if status is None:
            continue
        runs, refusal = (
            ("refused", None) if status.status == "retired" else _runs(node, target, is_superuser=is_superuser)
        )
        # Inline components have no editor update prompt. Their implementation still
        # matters when the target substitutes its own code for the saved class.
        if status.component_type == "CustomComponent" and runs != "saved_code":
            saved = node["data"]["node"]
            trusted = target.lookup.get(status.component_type, {})
            trusted_code = trusted.get("template", {}).get("code", {}).get("value")
            trusted_methods = {output.get("method") for output in trusted.get("outputs", [])}
            if saved["template"]["code"]["value"] != trusted_code or any(
                output.get("method") and output["method"] not in trusted_methods for output in saved.get("outputs", [])
            ):
                status.status = "customized"
        if status.status == "ok" and refusal is None:
            ok_nodes += 1
            continue
        result = _node_result(node, status, group_path, connected_fields, target.lookup, user_id)
        result.runs = runs
        result.reasons += [refusal] if refusal else []
        if _loses_edits(result):
            result.reasons = [_reason("customized", None, _EDITS_DO_NOT_RUN)]
        nodes.append(result)
    return nodes, ok_nodes


def flow_status(nodes: list[NodeResult]) -> str:
    if any(node.status in _FAILING or node.runs == "refused" or _loses_edits(node) for node in nodes):
        return "fail"
    if any(reason["code"] in _WARNING for node in nodes for reason in node.reasons):
        return "warn"
    return "ok"


def _node_result(
    node: dict,
    status: NodeStatus,
    group_path: tuple[str, ...],
    connected_fields: set[str] | None,
    lookup: Mapping[str, dict],
    user_id: str | None,
) -> NodeResult:
    node_info = node.get("data", {}).get("node", {})
    entry = lookup.get(status.component_type, {})
    result = NodeResult(
        id=status.node_id,
        group_path=list(group_path),
        type=status.component_type,
        display_name=status.display_name,
        status=status.status,
        bundle=entry.get("bundle"),
    )
    if status.status == "blocked":
        result.bundle = _missing_bundle(status.component_type, node_info)
        result.reasons = [
            _reason("bundle_not_installed", None, f"the {result.bundle} bundle is not installed")
            if result.bundle
            else _reason(
                "custom_type_missing",
                None,
                f"{status.component_type} is a missing custom component; pass its folder with --components-path",
            )
        ]
    elif status.status == "retired":
        result.replacement = status.replacement or None
        replacement = (
            f". Replace with {', '.join(map(replacement_label, result.replacement))}" if result.replacement else ""
        )
        result.reasons = [_reason("retired", None, f"retired in {status.retired_in}{replacement}")]
    elif status.status == "customized":
        result.reasons = [_reason("customized", None, "the saved code was edited")]
    elif status.status != "ok":
        rebuilt, failure = _dry_run(entry, node_info, user_id)
        unverified = [warning for warning in rebuilt.warnings if warning.get("unverified", False)] if rebuilt else []
        reasons = (
            [asdict(reason) for reason in breaking_reasons(rebuilt.node, node_info, connected_fields)]
            if rebuilt
            else []
        )
        state_reasons = _saved_value_reasons(rebuilt.node, node_info) if rebuilt else []
        uncertain_values = [reason for reason in state_reasons if reason["code"] == "could_not_verify"]
        known_fields = {reason["field"] for reason in reasons}
        reasons += [
            reason
            for reason in state_reasons
            if reason["code"] != "could_not_verify" and reason["field"] not in known_fields
        ]
        if rebuilt is not None and (unverified or uncertain_values):
            unresolved = {
                name for warning in unverified if warning.get("inputs_unverified", False) for name in warning["fields"]
            }
            outputs_unverified = any(warning.get("outputs_unverified", False) for warning in unverified)
            outputs = {output.get("name") for output in rebuilt.node.get("outputs", [])}
            # Run Flow joins node IDs and discovered output names with "~". MCP Tools outputs stay fixed.
            reasons = [
                reason
                for reason in reasons
                if not (
                    (reason["code"] == "field_removed" and reason["field"] in unresolved)
                    or (
                        reason["code"] == "output_changed"
                        and outputs_unverified
                        and status.component_type == "RunFlow"
                        and isinstance(reason["field"], str)
                        and "~" in reason["field"]
                        and reason["field"] not in outputs
                    )
                )
            ]
            result.status = "outdated_breaking" if reasons else "could_not_verify"
            if failure or unverified:
                uncertain_values.append(
                    failure or _reason("could_not_verify", None, "the update could not verify the generated fields")
                )
            result.reasons = [*reasons, *uncertain_values]
            result.dry_run = {"result": "could_not_verify"}
        elif failure is not None:
            # The rule's own verdict stands, and the node says why the dry run could not decide.
            reasons = [asdict(reason) for reason in breaking_reasons(entry, node_info, connected_fields)]
            result.reasons = [*reasons, failure]
            result.dry_run = {"result": failure["code"]}
        else:
            result.status = "outdated_breaking" if reasons else "outdated_safe"
            result.reasons = reasons
            result.dry_run = {"result": "loses" if reasons else "keeps"}
    return result


def _saved_value_reasons(rebuilt_node: dict, saved_node: dict) -> list[dict[str, str | None]]:
    """Check the state actually carried through an update, beyond its field declarations."""
    rebuilt_template = rebuilt_node.get("template", {})
    reasons = []
    for name, saved_field in saved_node.get("template", {}).items():
        rebuilt_field = rebuilt_template.get(name)
        if name == "code" or not isinstance(saved_field, dict) or not isinstance(rebuilt_field, dict):
            # The structural rule already reports fields the update removes.
            continue
        if can_replace_empty_field(saved_field, rebuilt_field):
            continue
        if saved_field.get("file_path") and saved_field["file_path"] != rebuilt_field.get("file_path"):
            # The isolated checker cannot prove whether the source installation's upload exists.
            reasons.append(
                _reason("could_not_verify", name, f"the update could not verify {name}'s saved file reference")
            )
        elif (saved_field.get("value") is not None or saved_field.get("type") != rebuilt_field.get("type")) and (
            saved_field.get("value") != rebuilt_field.get("value")
            or bool(saved_field.get("load_from_db")) != bool(rebuilt_field.get("load_from_db"))
        ):
            reasons.append(
                _reason("value_dropped", name, f"the update does not preserve {name}'s saved value or reference")
            )
    return reasons


_EDITS_DO_NOT_RUN = "the saved edits will not run: this server runs its own code for this component"


def _loses_edits(node: NodeResult) -> bool:
    """A customized node the upgraded server runs with its own code: the flow will not behave as saved."""
    return node.status == "customized" and node.runs == "server_code"


def _runs(node: dict, target: Target, *, is_superuser: bool) -> tuple[str, dict | None]:
    """What the upgraded server executes for ``node``, and the ``refused`` reason when it executes nothing.

    The runtime's own checks decide, as a build for the owner runs them: the build policy, then
    the rule the code-execution gate applies when such a component runs.
    """
    data = node.get("data", {})
    payload = {"nodes": [copy.deepcopy(node)], "edges": []}
    try:
        validate_catalog_policy_for_flow(payload, snapshot=target.catalog_policy, cache=target.components)
        migrate_flow_payload(payload)
        sanitized = prepare_flow_build_for_user_from_cache(
            payload,
            is_superuser=is_superuser,
            settings=target.settings,
            cache=target.components,
            catalog_policy_snapshot=target.catalog_policy,
        )
    except CustomComponentValidationError as exc:
        return "refused", _reason("refused", None, str(exc))
    if is_code_execution_component(data.get("type"), data.get("node", {}).get("display_name")) and (
        refusal := code_execution_refusal(target.settings, is_superuser=is_superuser)
    ):
        return "refused", _reason("refused", None, refusal)
    # Stored code runs only when custom code is allowed and admin-only rules did not swap in the
    # server's copy (resolve_trusted_code_for_build); restricted builds run the server's code.
    if sanitized is None and target.settings.allow_custom_components:
        return "saved_code", None
    return "server_code", None


@dataclass
class _RebuildOutcome:
    node: dict
    warnings: list[ComponentUpdateWarning]


def _dry_run(
    entry: Mapping[str, Any], saved_node: dict, user_id: str | None
) -> tuple[_RebuildOutcome | None, dict | None]:
    """Return the node the editor's Update makes from ``saved_node`` with ``entry``'s code, or why there is none.

    The update runs in its own thread and event loop, so a time limit can stop waiting for it. A
    thread past the limit is left to end on its own; it is a daemon, so it never holds the process.
    """
    # Refusals are process-wide because callbacks can use asyncio executor threads.
    # Do not attribute an abandoned callback's later calls to another component.
    for earlier in tuple(_timed_out_dry_runs):
        if not earlier.is_alive():
            _timed_out_dry_runs.discard(earlier)
    if _timed_out_dry_runs:
        return None, _reason(
            "could_not_verify", None, "an earlier component update is still running after its time limit"
        )
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["node"] = asyncio.run(_update(entry, copy.deepcopy(saved_node), user_id))
        except BaseException as exc:  # noqa: BLE001 - whatever the component raises is reported on the node
            outcome["error"] = exc

    _refused_calls.clear()
    thread = threading.Thread(target=run, name="upgrade-check-dry-run", daemon=True)
    thread.start()
    thread.join(DRY_RUN_SECONDS)
    if thread.is_alive():
        _timed_out_dry_runs.add(thread)
    if _refused_calls:
        # Completed partial rebuilds identify unverified fields through warnings filtered above.
        # A timeout has no completed outcome or warnings to identify which fields are missing.
        refused = _refused_calls[0]
        operation = "a network call" if refused.startswith("socket.") else "a child process launch"
        return outcome.get("node"), _reason(
            "could_not_verify",
            None,
            f"the update makes {operation}: {refused}",
        )
    if thread.is_alive():
        return None, _reason("could_not_verify", None, f"the update did not finish in {DRY_RUN_SECONDS:g} seconds")
    error = outcome.get("error")
    if isinstance(error, _BuildError):
        return None, _reason("build_failed", None, f"this release's code does not build: {_short(error)}")
    if error is not None:
        return None, _reason("could_not_verify", None, f"the update failed: {_short(error)}")
    return outcome["node"], None


class _BuildError(Exception):
    """This release's code for the node does not build."""


async def _update(entry: Mapping[str, Any], saved_node: dict, user_id: str | None) -> _RebuildOutcome:
    """What the editor's Update runs on the server, without the route's policy checks."""
    # The event loop already exists, so its own sockets (a local pair on Windows) are not refused.
    _dry_run_threads.add(threading.get_ident())
    try:
        metadata = saved_node.get("metadata")
        class_name = metadata.get("component_class_name") if isinstance(metadata, dict) else None
        try:
            built, instance = build_custom_component_template(
                Component(_code=entry["template"]["code"]["value"]),
                user_id=user_id,
                class_name=class_name if isinstance(class_name, str) and class_name else None,
            )
        except Exception as exc:
            raise _BuildError from exc
        warnings: list[ComponentUpdateWarning] = []
        node = await update_rebuilt_node(instance, built, saved_node, warnings=warnings)
        return _RebuildOutcome(node, warnings)
    finally:
        _dry_run_threads.discard(threading.get_ident())


def _refuse_network(event: str, args: tuple[Any, ...]) -> None:
    if _dry_run_threads and event in _PROCESS_EVENTS:
        try:
            trusted = event == "subprocess.Popen" and is_local_metadata_probe(args)
        except Exception:  # noqa: BLE001 - metadata validation failures must remain recorded refusals
            trusted = False
        if trusted:
            return
        _refused_calls.append(event)
        msg = f"the upgrade check refuses child processes ({event})"
        raise PermissionError(msg)
    if _dry_run_threads and event in _NETWORK_EVENTS:
        # connect and sendto get (socket, address); the lookups get the host first.
        target = args[1] if event in {"socket.connect", "socket.sendto", "socket.sendmsg"} else args[0]
        # The caller of a C socket method is the frame right above this hook.
        hook = inspect.currentframe()
        if event == "socket.connect" and _is_local_socketpair(hook.f_back if hook else None, target):
            return
        _refused_calls.append(f"{event} {target!r}")
        msg = f"the upgrade check refuses network calls ({event} {target!r})"
        raise ConnectionRefusedError(msg)


def _is_local_socketpair(caller: FrameType | None, address: object) -> bool:
    """Whether a connect is the standard library's socketpair fallback reaching its own loopback listener."""
    if caller is None or caller.f_code not in _SOCKETPAIR_CODES or caller.f_globals is not vars(socket):
        return False
    if not isinstance(address, tuple) or not address or not isinstance(address[0], str):
        return False
    try:
        return ipaddress.ip_address(address[0]).is_loopback
    except ValueError:
        return False


@functools.cache
def _install_network_guard() -> None:
    sys.addaudithook(_refuse_network)


def _missing_bundle(component_type: str, node_info: Mapping[str, Any]) -> str | None:
    """Name the bundle that ships a type this release lacks, or ``None`` for a custom type.

    The saved type, the address discovery stamped on the node, or its saved import path can name
    it: an ``ext:<bundle>:<Class>@<slot>`` address directly, a legacy name through the extension
    migration table.
    """
    table = _migration_table()
    metadata = node_info.get("metadata")
    module = metadata.get("module") if isinstance(metadata, dict) else None
    values = (component_type, node_info.get("namespaced_id"), module)
    # A saved canonical address takes precedence over a legacy class name. In particular,
    # @extra means a loose custom folder, even if its class name matches a shipped bundle.
    for value in values:
        if isinstance(value, str) and value.startswith("ext:"):
            return None if _is_custom_address(value) else value.split(":")[1]
    for value in values:
        if not isinstance(value, str):
            continue
        entry = table.lookup_bare(value) or table.lookup_import_path(value) or table.lookup_legacy_slot(value)
        address = entry.target if entry else value
        if address.startswith("ext:"):
            return address.split(":")[1]
    return None


def _is_custom_address(value: Any) -> bool:
    if not isinstance(value, str) or not value.startswith("ext:"):
        return False
    slot = value.rpartition("@")[2]
    return slot == SLOT_EXTRA or slot.startswith(f"{SLOT_EXTRA}-")


def _migration_table() -> MigrationTable:
    table, error = load_migration_table()  # cached for the process
    if table is None:
        msg = f"cannot read the extension migration table: {error.message if error else 'unknown error'}"
        raise RuntimeError(msg)
    return table


def _is_component(flow: SourceFlow) -> bool:
    """Read ``is_component`` the way the server does when the row left it unset."""
    if flow.is_component is not None:
        return flow.is_component
    data = flow.data or {}
    inferred = data.get("is_component")
    return bool(inferred) if inferred is not None else len(data.get("nodes", [])) == 1


def _reason(code: str, field_name: str | None, message: str) -> dict[str, str | None]:
    return {"code": code, "field": field_name, "message": message}


def _short(error: BaseException) -> str:
    """The innermost cause in one line, short enough for a report."""
    while error.__cause__ is not None:
        error = error.__cause__
    return textwrap.shorten(f"{type(error).__name__}: {error}", width=300, placeholder="...")
