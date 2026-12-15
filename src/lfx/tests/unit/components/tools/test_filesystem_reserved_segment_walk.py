"""Regression for the reserved-segment bypass in the walk-based search tools.

``read_file`` / ``write_file`` / ``edit_file`` reject any path that contains a
reserved segment (``.lfsig``, ``.components``) through ``_validate_path``.
``glob_search`` and ``grep_search`` only validate the caller-supplied base
path, then walk the tree and filter each discovered file with the deny list
alone. A plain ``grep_search("...", path=".")`` therefore returned lines from
``.components/*.py`` and ``.lfsig/*``, and ``glob_search("**/*")`` listed them.

The walk side must apply the same reservation the single-path tools apply,
including case variants and paths reached through a symlink.
"""

import json
import os
from pathlib import Path

import pytest
from lfx.components.files_and_knowledge.filesystem import FileSystemToolComponent

COMP_CANARY = "MSO_RESERVED_COMP_CANARY_991"
LFSIG_CANARY = "MSO_RESERVED_LFSIG_CANARY_882"
NESTED_CANARY = "MSO_RESERVED_NESTED_CANARY_773"
PUBLIC_NOTE = "MSO_PUBLIC_NOTE_111"
RESERVED_CANARIES = (COMP_CANARY, LFSIG_CANARY, NESTED_CANARY)


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("LANGFLOW_FS_TOOL_BASE_DIR", str(tmp_path))
    shared = tmp_path / "shared"
    (shared / ".components").mkdir(parents=True)
    (shared / ".lfsig").mkdir()
    (shared / "nested" / ".LfSig").mkdir(parents=True)
    (shared / "notes.txt").write_text(f"{PUBLIC_NOTE} MSO_RESERVED is mentioned here\n", encoding="utf-8")
    (shared / ".components" / "internal_comp.py").write_text(
        f"# internal\nSECRET_MARKER = '{COMP_CANARY}'\n", encoding="utf-8"
    )
    (shared / ".lfsig" / "manifest.sig").write_text(f"SIGNATURE = '{LFSIG_CANARY}'\n", encoding="utf-8")
    (shared / "nested" / ".LfSig" / "x.sig").write_text(f"SIGNATURE = '{NESTED_CANARY}'\n", encoding="utf-8")
    return shared


@pytest.fixture
def component(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> FileSystemToolComponent:  # noqa: ARG001
    c = FileSystemToolComponent(root_path="", read_only=False)
    # Shared mode keeps the test focused on the reservation, not on user-isolation plumbing.
    monkeypatch.setattr(c, "_resolve_auto_login", lambda: True)
    return c


def _is_reserved(path: str) -> bool:
    return any(part.casefold() in {".lfsig", ".components"} for part in Path(path).parts)


@pytest.mark.parametrize("output_mode", ["content", "files_with_matches", "count"])
def test_should_not_return_reserved_files_when_grep_walks_the_workspace(
    component: FileSystemToolComponent, output_mode: str
) -> None:
    result = component._grep_search("MSO_RESERVED", path=".", output_mode=output_mode)

    assert result["status"] == "ok"
    serialized = json.dumps(result)
    for canary in RESERVED_CANARIES:
        assert canary not in serialized, f"grep_search leaked reserved content {canary!r}: {result!r}"
    paths = [m if isinstance(m, str) else m["path"] for m in result["matches"]]
    assert not [p for p in paths if _is_reserved(p)], f"grep_search returned reserved paths: {paths!r}"
    assert paths == ["notes.txt"], f"benign file must stay searchable: {result!r}"


@pytest.mark.parametrize("glob", [None, "*.py", "*.sig", "*"])
def test_should_not_return_reserved_files_when_grep_uses_a_glob_filter(
    component: FileSystemToolComponent, glob: str | None
) -> None:
    result = component._grep_search("MSO_RESERVED", glob=glob, output_mode="content")

    assert result["status"] == "ok"
    for canary in RESERVED_CANARIES:
        assert canary not in json.dumps(result), f"grep_search(glob={glob!r}) leaked {canary!r}"


@pytest.mark.parametrize("pattern", ["**/*", "*", "*/", "**/*.py", "**/*.sig", "*/*", "nested/*/*"])
def test_should_not_list_reserved_paths_when_glob_walks_the_workspace(
    component: FileSystemToolComponent, pattern: str
) -> None:
    result = component._glob_search(pattern, path=".")

    assert result["status"] == "ok"
    leaked = [m for m in result["matches"] if _is_reserved(m)]
    assert not leaked, f"glob_search({pattern!r}) listed reserved paths: {leaked!r}"


def test_should_keep_benign_files_visible_to_glob(component: FileSystemToolComponent) -> None:
    result = component._glob_search("**/*")

    assert "notes.txt" in result["matches"]
    assert "nested" in result["matches"]


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs extra privileges on Windows")
def test_should_not_reach_reserved_files_through_a_symlink(component: FileSystemToolComponent, sandbox: Path) -> None:
    (sandbox / "alias").symlink_to(sandbox / ".components", target_is_directory=True)

    grep_result = component._grep_search(COMP_CANARY, output_mode="content")
    glob_result = component._glob_search("alias/*")
    read_result = component._read_file("alias/internal_comp.py")

    assert grep_result["matches"] == [], f"grep reached .components through a symlink: {grep_result!r}"
    assert glob_result["matches"] == [], f"glob reached .components through a symlink: {glob_result!r}"
    assert "error" in read_result, f"read_file reached .components through a symlink: {read_result!r}"
    assert COMP_CANARY not in json.dumps(read_result)


async def test_should_not_leak_reserved_content_through_the_agent_tools(component: FileSystemToolComponent) -> None:
    tools = {tool.name: tool for tool in await component._get_tools()}

    grep_out = tools["grep_search"].invoke({"pattern": "MSO_RESERVED", "path": ".", "output_mode": "content"})
    glob_out = tools["glob_search"].invoke({"pattern": "*/", "path": "."})
    read_out = tools["read_file"].invoke({"path": ".components/internal_comp.py"})

    for canary in RESERVED_CANARIES:
        assert canary not in grep_out, f"grep_search tool leaked {canary!r}"
    assert PUBLIC_NOTE in grep_out
    assert not [m for m in json.loads(glob_out)["matches"] if _is_reserved(m)], glob_out
    assert "is reserved" in json.loads(read_out)["error"]
