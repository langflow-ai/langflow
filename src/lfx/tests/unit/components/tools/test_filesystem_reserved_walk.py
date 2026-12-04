"""Regression for #16788: walk-based search tools bypass the reservation.

``_validate_path`` blocks ``.lfsig`` / ``.components`` on caller-supplied
paths, but ``_glob_search`` and ``_grep_search`` discover files by walking
the tree and filtered each one only through the credential deny-list,
never the reservation. A single search request therefore returned reserved
file paths and contents that ``read_file`` refuses.

The walk-side filter must apply the same confinement as the argument side:
every case variant, at any depth, including symlink aliases, without
over-blocking benign files and without letting denied entries walk past
``GLOB_SCAN_CEILING``.
"""

import json
import os
from pathlib import Path

import pytest
from lfx.components.files_and_knowledge import filesystem as filesystem_module
from lfx.components.files_and_knowledge.filesystem import FileSystemToolComponent

COMP_CANARY = "MSO_RESERVED_COMP_CANARY_991"
LFSIG_CANARY = "MSO_RESERVED_LFSIG_CANARY_882"
BENIGN_TEXT = "plain allowed note"
RESERVED_SEGMENTS = {".lfsig", ".components"}


def _reserved_hits(matches: list[str]) -> list[str]:
    """Return matches whose path contains a reserved segment (any case)."""
    return [m for m in matches if RESERVED_SEGMENTS & {part.casefold() for part in Path(m).parts}]


def _make_component(base_dir: Path, monkeypatch: pytest.MonkeyPatch) -> FileSystemToolComponent:
    monkeypatch.setenv("LANGFLOW_FS_TOOL_BASE_DIR", str(base_dir))
    c = FileSystemToolComponent(root_path="", read_only=False)
    # Shared mode keeps the test focused on the reservation guard, not on
    # user-isolation plumbing.
    monkeypatch.setattr(c, "_resolve_auto_login", lambda: True)
    return c


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    shared = tmp_path / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "notes.txt").write_text(BENIGN_TEXT, encoding="utf-8")
    (shared / ".components").mkdir()
    (shared / ".components" / "internal_comp.py").write_text(f"SECRET_MARKER = '{COMP_CANARY}'\n", encoding="utf-8")
    (shared / ".lfsig").mkdir()
    (shared / ".lfsig" / "manifest.sig").write_text(f"SIGNATURE = '{LFSIG_CANARY}'\n", encoding="utf-8")
    nested = shared / "subdir" / ".components"
    nested.mkdir(parents=True)
    (nested / "nested.py").write_text(f"NESTED = '{COMP_CANARY}'\n", encoding="utf-8")
    return shared


@pytest.fixture
def component(sandbox: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FileSystemToolComponent:  # noqa: ARG001
    # Base dir is tmp_path (the PARENT of shared/): the root resolves to
    # <BASE>/shared in AUTO_LOGIN mode, matching where `sandbox` wrote.
    return _make_component(tmp_path, monkeypatch)


class TestGlobWalkReservation:
    def test_glob_should_omit_reserved_paths(self, component: FileSystemToolComponent) -> None:
        result = component._glob_search("**/*")

        assert result.get("status") == "ok", result
        hits = _reserved_hits(result["matches"])
        assert hits == [], f"glob leaked reserved paths: {hits}"
        assert "notes.txt" in result["matches"], "benign file was over-blocked"
        assert result["truncated"] is False, "small complete walk must not report truncation"

    def test_glob_walks_into_subdirs_but_omits_nested_reserved(self, component: FileSystemToolComponent) -> None:
        result = component._glob_search("**/*")

        assert result.get("status") == "ok", result
        top_level = {Path(m).parts[0] for m in result["matches"] if Path(m).parts}
        assert "subdir" in top_level, "walk did not reach the nested branch at all"
        assert _reserved_hits(result["matches"]) == [], (
            "nested reserved path (subdir/.components/...) escaped the walk-side filter"
        )

    def test_glob_should_omit_uppercase_reserved_variant(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # Fresh sandbox with only the uppercase variant: NTFS/APFS would
        # collide `.LFSIG` with `.lfsig`, so the lowercase dirs are absent.
        shared = tmp_path / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        (shared / "notes.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        (shared / ".LFSIG").mkdir()
        (shared / ".LFSIG" / "up.json").write_text(LFSIG_CANARY, encoding="utf-8")
        component = _make_component(tmp_path, monkeypatch)

        result = component._glob_search("**/*")

        assert result.get("status") == "ok", result
        hits = _reserved_hits(result["matches"])
        assert hits == [], f"glob leaked uppercase reserved variant: {hits}"
        assert "notes.txt" in result["matches"]


class TestGrepWalkReservation:
    def test_grep_content_should_not_leak_reserved_content(self, component: FileSystemToolComponent) -> None:
        result = component._grep_search(COMP_CANARY, output_mode="content")

        assert result.get("status") == "ok", result
        assert result["matches"] == [], f"grep leaked reserved content: {result['matches']!r}"

    def test_grep_should_not_leak_lfsig_content(self, component: FileSystemToolComponent) -> None:
        result = component._grep_search(LFSIG_CANARY, output_mode="content")

        assert result.get("status") == "ok", result
        assert result["matches"] == [], f"grep leaked .lfsig content: {result['matches']!r}"

    def test_grep_files_with_matches_should_omit_reserved(self, component: FileSystemToolComponent) -> None:
        result = component._grep_search(COMP_CANARY, output_mode="files_with_matches")

        assert result.get("status") == "ok", result
        assert _reserved_hits(result["matches"]) == [], f"grep leaked reserved paths: {result['matches']!r}"

    def test_grep_count_mode_should_omit_reserved(self, component: FileSystemToolComponent) -> None:
        result = component._grep_search(COMP_CANARY, output_mode="count")

        assert result.get("status") == "ok", result
        assert result["matches"] == [], f"grep count leaked reserved paths: {result['matches']!r}"

    def test_grep_should_still_return_benign_file(self, component: FileSystemToolComponent) -> None:
        result = component._grep_search(BENIGN_TEXT, output_mode="files_with_matches")

        assert result.get("status") == "ok", result
        assert result["matches"] == ["notes.txt"], "benign file was over-blocked"

    def test_grep_should_omit_uppercase_reserved_variant(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        shared = tmp_path / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        (shared / "notes.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        (shared / ".LFSIG").mkdir()
        (shared / ".LFSIG" / "up.json").write_text(LFSIG_CANARY, encoding="utf-8")
        component = _make_component(tmp_path, monkeypatch)

        result = component._grep_search(LFSIG_CANARY, output_mode="content")

        assert result.get("status") == "ok", result
        assert result["matches"] == [], f"grep leaked uppercase reserved variant: {result['matches']!r}"


class TestArgumentSideReservationStillEnforced:
    """The `_validate_path` refactor must not weaken the original guard."""

    def test_read_file_should_report_reserved_error(self, component: FileSystemToolComponent) -> None:
        result = component._read_file(".components/internal_comp.py")

        assert "error" in result, f"reserved path became readable: {result!r}"
        assert "reserved" in result["error"].lower()
        assert COMP_CANARY not in json.dumps(result)

    @pytest.mark.skipif(os.name == "nt", reason="symlink semantics differ on Windows")
    def test_read_file_symlink_alias_to_reserved_is_blocked(
        self, component: FileSystemToolComponent, sandbox: Path
    ) -> None:
        """A symlink with an innocuous name must not alias a reserved target.

        `_validate_path` re-checks the RESOLVED path through the deny-list;
        with the reservation folded into that list, `alias ->
        .components/internal_comp.py` is refused exactly like a direct read.
        """
        alias = sandbox / "alias"
        alias.symlink_to(sandbox / ".components" / "internal_comp.py")

        result = component._read_file("alias")

        assert "error" in result, f"symlink alias bypassed the reservation: {result!r}"
        assert COMP_CANARY not in json.dumps(result)


class TestGlobScanCeiling:
    def test_denied_entries_count_toward_scan_ceiling(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Denied/reserved candidates must be charged against the scan budget.

        The ceiling exists to bound scan time on pathological trees. If only
        kept matches counted, a large denied tree (``.git`` here) would be
        walked in full with nothing charged, and the bound would stop
        applying exactly when it matters.
        """
        git_dir = sandbox / ".git"
        git_dir.mkdir()
        for i in range(10):
            (git_dir / f"f{i}.txt").write_text("x", encoding="utf-8")

        real_deny_list = filesystem_module._check_deny_list
        calls = {"n": 0}

        def counting_deny_list(path: str) -> str | None:
            calls["n"] += 1
            return real_deny_list(path)

        ceiling = 3
        monkeypatch.setattr(filesystem_module, "_check_deny_list", counting_deny_list)
        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", ceiling)

        result = component._glob_search("**/*")

        assert result.get("status") == "ok", result
        assert calls["n"] <= ceiling, (
            f"scan consulted the deny-list {calls['n']} times with GLOB_SCAN_CEILING={ceiling}; "
            "denied entries are not charged against the scan budget "
            "(a large denied/reserved tree can be walked unbounded)"
        )

    def test_scan_exhaustion_reports_truncated(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hitting the scan ceiling must set truncated, even with few kept matches.

        Denied candidates count against GLOB_SCAN_CEILING, so a denied-heavy
        tree can stop the walk before benign files are visited. Reporting
        truncated=False there would claim a completeness the walk never had.
        """
        git_dir = sandbox / ".git"
        git_dir.mkdir(exist_ok=True)
        for i in range(10):
            (git_dir / f"f{i}.txt").write_text("x", encoding="utf-8")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 3)

        result = component._glob_search("**/*")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True, "exhausted scan reported as complete"
        assert _reserved_hits(result["matches"]) == []
