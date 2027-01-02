"""Implementation of `lfx upgrade <flow.json>`."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

import typer

from lfx.upgrade.applier import apply_safe_upgrades
from lfx.upgrade.checker import CompatibilityReport, build_registry_lookup, check_flow_compatibility
from lfx.upgrade.registry import UpgradeRegistryError, load_upgrade_registry
from lfx.upgrade.retired import replacement_label
from lfx.utils.flow_envelope import merge_flow_envelope, split_flow_envelope

# ASCII status markers (no Unicode glyphs) so output is safe on Windows cp1252 consoles,
# where non-ASCII symbols would raise UnicodeEncodeError or render as mojibake.
_STATUS_MARKERS = {
    "ok": "[OK]",
    "outdated_safe": "[SAFE]",
    "outdated_breaking": "[BREAKING]",
    "blocked": "[BLOCKED]",
    "retired": "[RETIRED]",
    "customized": "[CUSTOMIZED]",
}


def load_registry_from_index() -> dict[str, Any]:
    """Load core and installed bundle templates for CLI compatibility checks.

    Raises:
        typer.Exit: if the bundled registry is empty or missing. Running the checker against
            an empty registry would silently classify *every* node as ``blocked``: a
            tooling-level failure masquerading as a flow-level problem. Fail loudly instead.
    """
    try:
        return load_upgrade_registry()
    except UpgradeRegistryError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc


def _print_report(report: CompatibilityReport) -> None:
    if report.is_clean:
        typer.echo("All components are up to date.")
        return

    for n in report.nodes:
        marker = _STATUS_MARKERS.get(n.status, "[?]")
        line = f"  {marker} {n.display_name} ({n.component_type}) - id: {n.node_id}"
        if n.status == "retired":
            replacement = ", ".join(map(replacement_label, n.replacement)) if n.replacement else "no direct replacement"
            line += f" - retired in {n.retired_in}, replace with: {replacement}"
        typer.echo(line)


def _publish_flow(flow_path: Path, payload: str) -> None:
    """Publish *payload* over the existing flow at *flow_path* atomically.

    Writing through a sibling temporary file keeps the original flow intact if the
    write or the swap fails.  ``flow_path`` is resolved first so a symlinked flow
    keeps pointing at its target, and the target's permissions are preserved on
    the replacement (``mkstemp`` creates it privately as 0600).
    """
    target = flow_path.resolve()
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            os.fchmod(handle.fileno(), mode)
        Path(tmp).replace(target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def upgrade_command(
    flow_path: Path,
    *,
    write: bool,
    strict: bool = False,
    registry: dict[str, Any] | None = None,
) -> None:
    if not flow_path.exists():
        typer.echo(f"Error: flow file does not exist: {flow_path}", err=True)
        raise typer.Exit(1)

    try:
        flow_data = json.loads(flow_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        typer.echo(f"Error reading flow: {e}", err=True)
        raise typer.Exit(1) from e

    # Exported Langflow flows may have an outer envelope:
    # {"name": ..., "data": {"nodes": [...], "edges": [...]}}
    # Split it off so the checker sees the inner graph; the envelope is re-attached on write.
    try:
        outer_envelope, inner_data = split_flow_envelope(flow_data)
    except TypeError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e

    all_types = registry if registry is not None else load_registry_from_index()
    # Build the registry lookup once and reuse it for both the check and the apply step.
    registry_lookup = build_registry_lookup(all_types)
    report = check_flow_compatibility(inner_data, all_types, registry=registry_lookup)

    _print_report(report)

    wrote_safe = False
    if write and report.has_safe_updates:
        updated_inner, count = apply_safe_upgrades(
            inner_data, all_types, report, return_count=True, registry=registry_lookup
        )
        # Preserve the on-disk shape: keep the envelope (with metadata) when present, else stay flat.
        output = merge_flow_envelope(outer_envelope, updated_inner, wrap_bare=False)
        payload = json.dumps(output, indent=2, ensure_ascii=False)
        _publish_flow(flow_path, payload)
        typer.echo(f"Wrote {count} safe upgrade(s) to {flow_path}")
        wrote_safe = True

    if report.has_blocked or report.has_breaking or report.has_retired:
        raise typer.Exit(1)

    # --strict: any component left not up to date is drift. Safe upgrades that were just
    # written no longer count; pending (unwritten) safe upgrades do.
    if strict and report.has_safe_updates and not wrote_safe:
        typer.echo(
            "Error: --strict: flow has pending safe upgrades. Re-run with --write to apply them.",
            err=True,
        )
        raise typer.Exit(1)

    # --write leaves customized components as they are, so they stay drift even after it.
    if strict and report.has_customized:
        typer.echo("Error: --strict: flow has customized components, which --write leaves unchanged.", err=True)
        raise typer.Exit(1)
