"""CLI tests for `lfx upgrade`."""

import json
import stat
import sys
from pathlib import Path

import pytest
import typer
from lfx.__main__ import app
from lfx.cli.upgrade import upgrade_command
from typer.testing import CliRunner

runner = CliRunner()

REGISTRY_CODE = "class MyComp:\n    pass  # v2"
NODE_CODE = "class MyComp:\n    pass  # v1"


def _flow_json(code=NODE_CODE):
    return json.dumps(
        {
            "nodes": [
                {
                    "id": "n1",
                    "data": {
                        "id": "n1",
                        "type": "MyComp",
                        "node": {
                            "display_name": "My Component",
                            "edited": False,
                            "template": {"code": {"value": code}},
                            "outputs": [
                                {"name": "o", "display_name": "O", "types": ["M"], "method": "m", "allows_loop": False}
                            ],
                        },
                    },
                }
            ],
            "edges": [],
        }
    )


def _registry():
    return {
        "Cat": {
            "MyComp": {
                "template": {"code": {"value": REGISTRY_CODE}},
                "outputs": [{"name": "o", "display_name": "O", "types": ["M"], "method": "m", "allows_loop": False}],
                "metadata": {},
            }
        }
    }


@pytest.fixture
def flow_file(tmp_path):
    f = tmp_path / "flow.json"
    f.write_text(_flow_json(code=NODE_CODE))
    return f


@pytest.fixture
def clean_flow_file(tmp_path):
    f = tmp_path / "flow.json"
    f.write_text(_flow_json(code=REGISTRY_CODE))
    return f


def test_upgrade_reports_outdated_safe(flow_file, capsys):
    upgrade_command(flow_file, write=False, registry=_registry())
    captured = capsys.readouterr()
    assert "outdated_safe" in captured.out or "safe" in captured.out.lower()


def test_upgrade_reports_clean(clean_flow_file, capsys):
    upgrade_command(clean_flow_file, write=False, registry=_registry())
    captured = capsys.readouterr()
    assert "up to date" in captured.out.lower() or "clean" in captured.out.lower() or "ok" in captured.out.lower()


def test_upgrade_write_updates_file(flow_file):
    upgrade_command(flow_file, write=True, registry=_registry())
    updated = json.loads(flow_file.read_text())
    assert updated["nodes"][0]["data"]["node"]["template"]["code"]["value"] == REGISTRY_CODE


def test_upgrade_bare_flow_write_keeps_flat_shape(flow_file):
    """A bare (non-enveloped) flow written with --write stays flat: no spurious {"data": ...} wrapper.

    Only enveloped flows get re-wrapped on write; a flat graph must round-trip as a flat graph.
    """
    upgrade_command(flow_file, write=True, registry=_registry())
    written = json.loads(flow_file.read_text())
    assert "data" not in written  # still a bare graph, not wrapped in an envelope
    assert "nodes" in written
    assert written["nodes"][0]["data"]["node"]["template"]["code"]["value"] == REGISTRY_CODE


def test_upgrade_exits_nonzero_when_blocked(tmp_path):
    f = tmp_path / "flow.json"
    f.write_text(
        json.dumps(
            {
                "nodes": [
                    {
                        "id": "n1",
                        "data": {
                            "id": "n1",
                            "type": "GhostComponent",
                            "node": {
                                "display_name": "Ghost",
                                "edited": False,
                                "template": {"code": {"value": "some code"}},
                                "outputs": [],
                            },
                        },
                    }
                ],
                "edges": [],
            }
        )
    )
    with pytest.raises(typer.Exit) as exc_info:
        upgrade_command(f, write=False, registry={})
    assert exc_info.value.exit_code != 0


def test_upgrade_reports_retired_with_replacement_and_leaves_it(flow_file, capsys):
    registry = _registry()
    registry["Cat"]["MyComp"]["retired_in"] = "1.13.0"
    registry["Cat"]["MyComp"]["replacement"] = ["models_and_agents.Agent"]
    before = flow_file.read_text()

    with pytest.raises(typer.Exit) as exc_info:
        upgrade_command(flow_file, write=True, registry=registry)

    assert exc_info.value.exit_code == 1
    out = capsys.readouterr().out
    assert "[RETIRED] My Component (MyComp)" in out
    assert "retired in 1.13.0, replace with: Agent" in out
    assert flow_file.read_text() == before


@pytest.fixture
def customized_flow_file(tmp_path):
    flow = json.loads(_flow_json(code=NODE_CODE))
    flow["nodes"][0]["data"]["node"]["edited"] = True
    f = tmp_path / "flow.json"
    f.write_text(json.dumps(flow))
    return f


def test_upgrade_reports_customized_and_leaves_it(customized_flow_file, capsys):
    before = customized_flow_file.read_text()

    upgrade_command(customized_flow_file, write=True, registry=_registry())

    assert "[CUSTOMIZED] My Component (MyComp)" in capsys.readouterr().out
    assert customized_flow_file.read_text() == before


def test_upgrade_file_not_found():
    result = runner.invoke(app, ["upgrade", "/nonexistent/flow.json"])
    assert result.exit_code != 0
    assert "not found" in result.output.lower() or "does not exist" in result.output.lower()


# ---------------------------------------------------------------------------
# Outer-envelope flow handling
# ---------------------------------------------------------------------------


def test_upgrade_outer_envelope_flow_finds_nodes(tmp_path, capsys):
    """Lfx upgrade must detect nodes in Langflow's exported outer-envelope format.

    Langflow exports flows as {"name": "...", "data": {"nodes": [...], "edges": []}}.
    Before the fix, check_flow_compatibility received the outer dict, got nodes=[], and
    always reported 'all up to date' regardless of actual node state.
    """
    envelope_flow = {
        "name": "My Flow",
        "description": "test",
        "data": {
            "nodes": [
                {
                    "id": "n1",
                    "data": {
                        "id": "n1",
                        "type": "MyComp",
                        "node": {
                            "display_name": "My Component",
                            "edited": False,
                            "template": {"code": {"value": NODE_CODE}},
                            "outputs": [
                                {"name": "o", "display_name": "O", "types": ["M"], "method": "m", "allows_loop": False}
                            ],
                        },
                    },
                }
            ],
            "edges": [],
        },
    }
    f = tmp_path / "flow.json"
    f.write_text(json.dumps(envelope_flow))

    upgrade_command(f, write=False, registry=_registry())
    captured = capsys.readouterr()

    # Must find the outdated node — not falsely report "all up to date"
    assert "outdated_safe" in captured.out or "safe" in captured.out.lower(), (
        f"Expected outdated_safe in output but got: {captured.out!r}"
    )


def test_upgrade_outer_envelope_write_updates_inner_nodes(tmp_path):
    """--write on an outer-envelope flow must update nodes inside data.nodes AND preserve envelope metadata."""
    envelope_flow = {
        "name": "My Flow",
        "description": "envelope flow",
        "endpoint_name": "my-endpoint",
        "is_component": False,
        "tags": ["fixture"],
        "data": {
            "nodes": [
                {
                    "id": "n1",
                    "data": {
                        "id": "n1",
                        "type": "MyComp",
                        "node": {
                            "display_name": "My Component",
                            "edited": False,
                            "template": {"code": {"value": NODE_CODE}},
                            "outputs": [
                                {"name": "o", "display_name": "O", "types": ["M"], "method": "m", "allows_loop": False}
                            ],
                        },
                    },
                }
            ],
            "edges": [],
        },
    }
    f = tmp_path / "flow.json"
    f.write_text(json.dumps(envelope_flow))

    upgrade_command(f, write=True, registry=_registry())

    written = json.loads(f.read_text())
    # The envelope must be preserved on write so the flow remains re-importable into Langflow.
    assert written.get("name") == "My Flow"
    assert written.get("description") == "envelope flow"
    assert written.get("endpoint_name") == "my-endpoint"
    assert written.get("is_component") is False
    assert written.get("tags") == ["fixture"]
    nodes = written.get("data", {}).get("nodes", [])
    assert nodes, "Expected nodes inside data.nodes"
    assert nodes[0]["data"]["node"]["template"]["code"]["value"] == REGISTRY_CODE


# ---------------------------------------------------------------------------
# fail-fast when the bundled registry is empty/missing
# ---------------------------------------------------------------------------


def test_load_registry_from_index_raises_when_empty(monkeypatch):
    """A missing/empty bundled registry must fail loudly, not silently classify all-blocked."""
    from lfx.cli.upgrade import load_registry_from_index

    monkeypatch.setattr("lfx.interface.components._read_component_index", lambda _: None)
    with pytest.raises(typer.Exit) as exc_info:
        load_registry_from_index()
    assert exc_info.value.exit_code != 0


# ---------------------------------------------------------------------------
# --strict treats pending safe upgrades as drift
# ---------------------------------------------------------------------------


def test_strict_exits_nonzero_on_pending_safe(flow_file):
    with pytest.raises(typer.Exit) as exc_info:
        upgrade_command(flow_file, write=False, strict=True, registry=_registry())
    assert exc_info.value.exit_code != 0


def test_strict_with_write_exits_zero(flow_file):
    # --write applies the safe upgrade, so --strict has no remaining drift to fail on.
    upgrade_command(flow_file, write=True, strict=True, registry=_registry())
    updated = json.loads(flow_file.read_text())
    assert updated["nodes"][0]["data"]["node"]["template"]["code"]["value"] == REGISTRY_CODE


def test_strict_clean_exits_zero(clean_flow_file):
    # No pending upgrades -> --strict is a no-op and the command succeeds.
    upgrade_command(clean_flow_file, write=False, strict=True, registry=_registry())


def test_non_strict_pending_safe_exits_zero(flow_file):
    # Default (no --strict): pending safe upgrades do not fail the command.
    upgrade_command(flow_file, write=False, strict=False, registry=_registry())


def test_upgrade_write_failure_leaves_the_flow_intact(flow_file, monkeypatch):
    """A failed publish must not destroy the user's flow file.

    The upgrade rewrites the flow in place, so a crash, a full disk or an
    interrupt in the middle of the write used to leave the file truncated
    (and the upgrade unrecoverable).  Publishing through a sibling file that
    is swapped in with ``Path.replace`` means the original is untouched
    unless the swap itself succeeds.
    """
    original = flow_file.read_text(encoding="utf-8")

    def boom(_self, _target):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "replace", boom)

    with pytest.raises(OSError, match="No space left on device"):
        upgrade_command(flow_file, write=True, registry=_registry())

    assert flow_file.read_text(encoding="utf-8") == original


def test_upgrade_write_preserves_the_flow_permissions(flow_file):
    flow_file.chmod(0o640)

    upgrade_command(flow_file, write=True, registry=_registry())

    assert stat.S_IMODE(flow_file.stat().st_mode) == 0o640
    assert json.loads(flow_file.read_text())["nodes"][0]["data"]["node"]["template"]["code"]["value"] == REGISTRY_CODE


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_upgrade_write_follows_a_symlink_to_its_target(flow_file, tmp_path):
    link = tmp_path / "flow-link.json"
    link.symlink_to(flow_file)

    upgrade_command(link, write=True, registry=_registry())

    assert link.is_symlink()
    assert json.loads(flow_file.read_text())["nodes"][0]["data"]["node"]["template"]["code"]["value"] == REGISTRY_CODE


@pytest.mark.parametrize("write", [False, True])
def test_strict_exits_nonzero_on_customized(customized_flow_file, capsys, write):
    # --write never updates a customized component, so it stays drift with or without it.
    before = customized_flow_file.read_text()
    with pytest.raises(typer.Exit) as exc_info:
        upgrade_command(customized_flow_file, write=write, strict=True, registry=_registry())
    assert exc_info.value.exit_code == 1
    assert "customized components" in capsys.readouterr().err
    assert customized_flow_file.read_text() == before


@pytest.mark.parametrize("command", ["upgrade", "run", "serve"])
def test_help_says_retired_components_fail(command):
    result = runner.invoke(app, [command, "--help"], env={"COLUMNS": "200"})

    assert result.exit_code == 0
    assert "retired" in result.output


@pytest.mark.parametrize("command", ["run", "serve"])
def test_help_says_safe_refuses_customized_components_when_custom_components_are_blocked(command):
    result = runner.invoke(app, [command, "--help"], env={"COLUMNS": "200"})

    assert result.exit_code == 0
    # Rich wraps the help inside a box and colors it when CI forces a terminal (GITHUB_ACTIONS,
    # FORCE_COLOR), so drop the ANSI codes, borders and line breaks before matching.
    text = " ".join(typer.unstyle(result.output).replace("│", " ").split())
    assert "and on customized components when custom components are blocked" in text


@pytest.mark.parametrize(
    ("type_name", "label"),
    [
        ("Chroma", "Knowledge"),
        ("ext:chroma:ChromaVectorStoreComponent@official", "Knowledge"),
        ("MrscraperAiScraper", "MrScraper Scraper API"),
    ],
)
def test_upgrade_reports_missing_retired_bundle(flow_file, capsys, type_name, label):
    flow = json.loads(flow_file.read_text())
    flow["nodes"][0]["data"]["type"] = type_name
    original = json.dumps(flow)
    flow_file.write_text(original)
    with pytest.raises(typer.Exit) as error:
        upgrade_command(flow_file, write=True, registry={})
    assert error.value.exit_code == 1
    output = capsys.readouterr().out
    assert "[RETIRED]" in output
    assert f"retired in 1.13.0, replace with: {label}" in output
    assert flow_file.read_text() == original
