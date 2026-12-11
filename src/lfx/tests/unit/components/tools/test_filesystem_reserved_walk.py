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
import sys
from collections.abc import Iterator
from contextlib import contextmanager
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


def _force_scandir_name_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enumerate directories in name order so ceiling tests are deterministic.

    ``os.scandir`` order is filesystem-dependent; these tests need ``abig``
    walked before ``zbr`` so the ceiling fires inside the big branch rather
    than depending on creation order. Production traversal order is
    untouched: the replacement is installed through ``monkeypatch`` and
    removed when the test ends. pathlib's own ``glob`` keeps native order
    (it binds ``os.scandir`` at import), which these tests do not depend on.
    """
    real_scandir = os.scandir

    @contextmanager
    def sorted_scandir(path: str | bytes | os.PathLike) -> Iterator[list]:
        with real_scandir(path) as entries:
            yield sorted(entries, key=lambda entry: entry.name)

    monkeypatch.setattr(filesystem_module.os, "scandir", sorted_scandir)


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

    def test_reserved_named_symlink_does_not_surface_its_target(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        r"""A reserved-named symlink must not leak its allowed target via glob.

        The walk's final filter checks the resolved path only, so a symlink
        named ``.lfsig`` pointing at an allowed directory surfaced that
        target through the alias while read_file and grep reject the
        discovered name. Both the discovered workspace-relative name and
        the resolved target must pass the deny list.
        """
        shared = tmp_path / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        target = shared / "public"
        target.mkdir()
        (target / "benign.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        alias = shared / ".lfsig"
        try:
            alias.symlink_to(target, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        component = _make_component(tmp_path, monkeypatch)

        star = component._glob_search("*")
        assert star.get("status") == "ok", star
        assert star["matches"].count("public") == 1, (
            f"the allowed target must be listed once, through its real name only: {star['matches']}"
        )

        named = component._glob_search(".lfs*")
        assert named.get("status") == "ok", named
        assert named["matches"] == [], f"glob must not match through a reserved alias: {named['matches']}"

        recursive = component._glob_search("**/*.txt")
        assert recursive.get("status") == "ok", recursive
        assert [Path(m).parts for m in recursive["matches"]] == [("public", "benign.txt")], recursive["matches"]

    def test_backslash_posix_name_is_not_a_reserved_segment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        r"""On POSIX a backslash is a filename character, not a separator.

        Splitting every path with ``PureWindowsPath`` read a directory
        named ``x\.components`` as the reserved ``.components`` segment,
        so its benign files vanished from glob, grep, and read_file alike.
        The shared predicates must split with this platform's separators:
        real reserved directories stay blocked on both platforms, and all
        three tools agree on backslash names.
        """
        if os.name == "nt":
            pytest.skip("a backslash cannot appear inside a name on Windows")
        shared = tmp_path / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        weird = shared / "x\\.components"
        weird.mkdir()
        (weird / "notes.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        component = _make_component(tmp_path, monkeypatch)

        assert filesystem_module._check_deny_list("x\\.components/notes.txt") is None
        assert filesystem_module._subtree_denied("x\\.components") is False
        assert filesystem_module._check_deny_list(".components/notes.txt") is not None, (
            "a real reserved directory must stay blocked after the separator fix"
        )

        glob_result = component._glob_search("**/*")
        assert glob_result.get("status") == "ok", glob_result
        assert "x\\.components/notes.txt" in glob_result["matches"], glob_result

        grep_result = component._grep_search(BENIGN_TEXT, output_mode="files_with_matches")
        assert grep_result.get("status") == "ok", grep_result
        assert grep_result["matches"] == ["x\\.components/notes.txt"], grep_result

        read_result = component._read_file("x\\.components/notes.txt")
        assert read_result.get("status") == "ok", read_result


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
        """Denied candidates must be charged against the scan budget.

        The ceiling exists to bound scan time on pathological trees. If only
        kept matches counted, denied entries that still surface during the
        walk (a reserved directory the top-level selector names, a
        credential-shaped file) would cost nothing, and the bound would
        stop applying exactly when it matters. Asserting on results, not
        deny-list call counts, keeps the check independent of how many
        filter predicates the collector evaluates per candidate.
        """
        git_dir = sandbox / ".git"
        git_dir.mkdir()
        for i in range(10):
            (git_dir / f"f{i}.txt").write_text("x", encoding="utf-8")

        # pathlib's glob keeps native scandir order; sort it so the three
        # charged reserved entries (.components, .git, .lfsig) precede the
        # benign tail deterministically on every filesystem.
        real_glob = Path.glob

        def name_sorted_glob(self: Path, pattern: str, *args: object, **kwargs: object) -> Iterator[Path]:
            return iter(sorted(real_glob(self, pattern, *args, **kwargs), key=lambda p: p.name))

        monkeypatch.setattr(Path, "glob", name_sorted_glob)

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 3)
        truncated = component._glob_search("**/*")

        assert truncated.get("status") == "ok", truncated
        assert truncated["truncated"] is True, "an exhausted scan must report truncation"
        assert "notes.txt" not in truncated["matches"], (
            "notes.txt sits after three charged reserved entries and must not fit a ceiling of 3"
        )
        assert _reserved_hits(truncated["matches"]) == []

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 4)
        full = component._glob_search("**/*")

        assert full.get("status") == "ok", full
        assert "notes.txt" in full["matches"], "one more budget slot should reach the benign file"

    def test_scan_exhaustion_reports_truncated(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hitting the scan ceiling must set truncated, even with few kept matches.

        Candidates dropped by the deny-list count against GLOB_SCAN_CEILING,
        so a tree full of denied entries can still stop the walk before
        benign files are visited (denied subtrees are pruned, but a denied
        directory the pattern names directly, or credential-shaped files,
        are charged). Reporting truncated=False there would claim a
        completeness the walk never had.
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


class TestGlobDeniedSubtreePruning:
    """Round-2 review of #16788: denied trees must not exhaust the scan budget.

    Native ``Path.glob`` cannot skip a directory once it starts walking, so
    a large ``.git`` consumed every scan slot before any benign file was
    reached. The walker now prunes wholly denied subtrees during traversal;
    these tests pin both halves of that fix: pruning keeps benign branches
    reachable, and an exhausted scan still names the branches it never
    entered.
    """

    def test_large_denied_tree_does_not_starve_benign_files(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        git_dir = sandbox / ".git"
        git_dir.mkdir()
        for i in range(60):
            (git_dir / f"o{i:02d}.txt").write_text("x", encoding="utf-8")
        # Created after `.git`, so a walk that cannot prune spends its
        # whole budget inside `.git` before ever reaching this branch.
        late = sandbox / "zlast"
        late.mkdir()
        (late / "keep.txt").write_text(BENIGN_TEXT, encoding="utf-8")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 30)

        result = component._glob_search("**/*")

        assert result.get("status") == "ok", result
        assert result["truncated"] is False, (
            "the scan exhausted itself even though the denied tree should "
            "have been pruned before any of its entries were charged"
        )
        assert any(Path(m).parts[:2] == ("zlast", "keep.txt") for m in result["matches"]), (
            "benign branch starved by denied tree"
        )
        assert not any(Path(m).parts[0] == ".git" for m in result["matches"])
        assert _reserved_hits(result["matches"]) == []

    def test_exhausted_scan_names_branches_it_never_entered(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ceiling exhaustion must name unfinished branches, not just dropped matches.

        The omitted-tail computation only knows branches whose matches were
        charged and then dropped. When the ceiling fires before any
        candidate from a branch is charged, that branch must still be
        reported so the agent can retry with ``path=<branch>``; a branch
        the ceiling stopped part-way through must be reported too, since
        its unsearched files are missing from the answer just the same.
        """
        _force_scandir_name_order(monkeypatch)
        big = sandbox / "abig"
        big.mkdir()
        for i in range(40):
            (big / f"f{i:02d}.txt").write_text("x", encoding="utf-8")
        late = sandbox / "zbr"
        late.mkdir()
        (late / "keep.txt").write_text(BENIGN_TEXT, encoding="utf-8")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 15)

        result = component._glob_search("**/*")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True
        branches = result["truncated_branches"]
        assert "zbr" in branches, f"unsearched branch missing from truncation signal: {branches}"
        assert "abig" in branches, "a partially scanned branch must be named so the agent can retry it"

    def test_exhausted_scan_names_a_partially_scanned_branch(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A branch the ceiling stopped inside must be named for retry.

        The walk enters ``abig`` and charges some of its files before the
        ceiling fires. ``_unsearched_branches`` used to skip any branch the
        walk had touched, so a workspace whose only real branch was
        partially scanned reported ``truncated: true`` with no branch at
        all and the agent had nowhere to retry.
        """
        big = sandbox / "abig"
        big.mkdir()
        for i in range(40):
            (big / f"f{i:02d}.txt").write_text("x", encoding="utf-8")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 15)

        result = component._glob_search("**/*")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True
        assert "abig" in result["truncated_branches"], (
            "a partially scanned branch must be named so the agent can retry it"
        )

    def test_zero_width_pass_does_not_complete_recursive_branch(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A leading ``**`` marks completion only after its recursive pass.

        For ``**/*/*.txt`` the zero-width step finishes the shallow
        ``docs/*.txt`` selector and used to record ``docs`` complete, but
        the outer recursive walk still has to scan ``docs/sub/*.txt``.
        When the ceiling fires there, ``docs`` must still be reported as
        unfinished; only the traversal that owns the full top-level branch
        may record completion.
        """
        docs = sandbox / "docs"
        docs.mkdir()
        for i in range(2):
            (docs / f"d{i}.txt").write_text("x", encoding="utf-8")
        sub = docs / "sub"
        sub.mkdir()
        for i in range(40):
            (sub / f"s{i:02d}.txt").write_text("x", encoding="utf-8")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 15)

        result = component._glob_search("**/*/*.txt")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True
        assert "docs" in result["truncated_branches"], "the shallow selector completed but the recursive pass did not"

    def test_exhausted_scan_scoped_hints_are_workspace_relative(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hints from a scoped search must be retryable with ``path=<hint>``.

        ``_unsearched_branches`` reports names relative to the search base,
        but ``truncated_branches`` is consumed as workspace-relative paths.
        A scoped search must therefore prefix the hint with the scope, or
        the agent's retry lands in the wrong directory.
        """
        big = sandbox / "subdir" / "abig"
        big.mkdir()
        for i in range(40):
            (big / f"f{i:02d}.txt").write_text("x", encoding="utf-8")
        late = sandbox / "subdir" / "zbr"
        late.mkdir()
        (late / "keep.txt").write_text(BENIGN_TEXT, encoding="utf-8")

        _force_scandir_name_order(monkeypatch)
        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 15)

        result = component._glob_search("**/*", path="subdir")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True
        branches = result["truncated_branches"]
        hint = str(Path("subdir") / "zbr")
        assert hint in branches, f"scoped hint is not workspace-relative: {branches}"
        assert "zbr" not in branches, "base-relative hint would retry the wrong directory"

    def test_symlink_alias_of_denied_subtree_does_not_starve_benign_files(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A symlink alias must not spend the budget inside the denied subtree.

        Non-``**`` segments are delegated to ``Path.glob``, which follows
        symlinks, so ``pub -> .git`` would otherwise list the aliased
        directory's children; each child is charged against the ceiling
        before the caller's resolved-path filter drops it, starving later
        branches. The descent must be skipped on the resolved path.
        """
        git_dir = sandbox / ".git"
        git_dir.mkdir()
        for i in range(60):
            (git_dir / f"o{i:02d}.txt").write_text("x", encoding="utf-8")
        alias = sandbox / "pub"
        try:
            alias.symlink_to(git_dir, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        late = sandbox / "zok"
        late.mkdir()
        (late / "keep.txt").write_text(BENIGN_TEXT, encoding="utf-8")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 30)

        result = component._glob_search("*/*")

        assert result.get("status") == "ok", result
        assert result["truncated"] is False, (
            "the scan descended through a symlink alias of a denied subtree "
            "and exhausted its budget before reaching benign branches"
        )
        assert any(Path(m).parts[:2] == ("zok", "keep.txt") for m in result["matches"]), (
            "benign branch starved by symlink-aliased denied tree"
        )
        assert _reserved_hits(result["matches"]) == []

    def test_exhausted_scan_names_unentered_symlink_branch(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A symlinked directory the walker follows must be hintable.

        Non-``**`` segments resolve symlinks, so ``link*/*.txt`` descends
        into ``link`` before the ceiling fires. The hint list must use the
        same directory eligibility (follow symlinks) or the omitted branch
        disappears from ``truncated_branches`` and the agent gets no signal
        that matches under the link were skipped.
        """
        real = sandbox / "realdir"
        real.mkdir()
        for i in range(40):
            (real / f"f{i:02d}.txt").write_text("x", encoding="utf-8")
        link = sandbox / "link"
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 15)

        result = component._glob_search("link*/*.txt")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True
        assert "link" in result["truncated_branches"], (
            "the walker descended into the symlink but the hint list skipped it"
        )

    def test_exhausted_scan_names_credential_shaped_branch_for_pattern_retry(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A credential-shaped directory is hinted even though ``path=`` denies it.

        ``id_rsa/*.txt`` walks the directory (its children are allowed) and
        may stop inside it. The branch must still be named — the field
        contract requires omitted branches to be surfaced — but ``path=`` of
        the hint is denied by design (credential basename), so the
        documented recovery for this hint is narrowing ``pattern`` from the
        workspace root, which the tool description states.
        """
        creds = sandbox / "id_rsa"
        creds.mkdir()
        for i in range(40):
            (creds / f"f{i:02d}.txt").write_text("x", encoding="utf-8")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 15)

        result = component._glob_search("id_rsa/*.txt")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True
        assert "id_rsa" in result["truncated_branches"], (
            "the omitted branch must be named even when it cannot be a path scope"
        )
        assert any(Path(m).parts[:1] == ("id_rsa",) for m in result["matches"]), (
            "allowed children of a credential-shaped directory must stay searchable"
        )
        with pytest.raises(PermissionError):
            component._validate_path("id_rsa")

    def test_exhausted_scan_does_not_cap_branch_hints(
        self, component: FileSystemToolComponent, sandbox: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The hint list must not reuse the match-result limit.

        With more than ``GLOB_RESULT_LIMIT`` unsearched branches, slicing
        the hint list to that limit silently drops branches that have
        neither matches nor recovery hints (the omitted-tail set is empty
        when no kept match was dropped past the result cap). Hints stay
        uncapped; only the match list is limited.
        """
        for i in range(105):
            d = sandbox / f"d{i:03d}"
            d.mkdir()
            (d / "f.txt").write_text("x", encoding="utf-8")

        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 3)

        result = component._glob_search("**/*.txt")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True
        branches = result["truncated_branches"]
        assert len(branches) > filesystem_module.GLOB_RESULT_LIMIT, (
            f"branch hints were capped at the match limit: {len(branches)} hints"
        )
        # Total hint count alone can pass when the base hint "." masks a
        # dropped directory: derive the omitted branches from the fixture
        # and the returned matches and require each one to be named.
        matched_dirs = {Path(match).parts[0] for match in result["matches"]}
        omitted_dirs = {f"d{i:03d}" for i in range(105)} - matched_dirs
        assert omitted_dirs, "fixture must leave directories unsearched"
        missing = sorted(omitted_dirs - set(branches))
        assert not missing, f"omitted branches missing from the hints: {missing[:5]}"

    def test_exhausted_scan_names_base_when_only_files_remain_unsearched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A wall of denied files in the base leaves no branch hint to name.

        The ceiling charges every yielded candidate, so credential-shaped
        files ahead of a later match exhaust the budget inside the search
        base's own entry list. Files are not directories, so no branch hint
        can name what was skipped: the search base itself must appear in
        ``truncated_branches`` so the agent can retry ``path=<base>`` with a
        narrower ``pattern``, which charges only the entries the narrowed
        pattern yields and steps over the wall.
        """
        shared = tmp_path / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 5)
        for i in range(5):
            (shared / f"id_rsa_{i:02d}").write_text("x", encoding="utf-8")
        (shared / "notes.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        # The walker delegates ``*`` to native ``Path.glob``, whose entry
        # order is filesystem-dependent. Sort matches by name so the denied
        # wall is charged before ``notes.txt``: the first scan must omit the
        # file for the retry to demonstrate recovery instead of re-finding
        # a match that was never lost.
        native_glob = Path.glob

        def name_sorted_glob(self: Path, pattern: str, **kwargs: object) -> list[Path]:
            return sorted(native_glob(self, pattern, **kwargs), key=lambda match: match.name)

        monkeypatch.setattr(Path, "glob", name_sorted_glob)
        component = _make_component(tmp_path, monkeypatch)

        result = component._glob_search("*")

        assert result.get("status") == "ok", result
        assert result["truncated"] is True, "the denied wall must exhaust the ceiling"
        assert "notes.txt" not in result["matches"], (
            "the denied wall was charged before notes.txt; the first scan must omit it"
        )
        assert "." in result["truncated_branches"], "the search base holds unsearched files but no hint names it"
        retry = component._glob_search("notes.txt", path=".")
        assert retry.get("status") == "ok", retry
        assert retry["truncated"] is False
        assert "notes.txt" in retry["matches"], "path=<base hint> with a narrower pattern must recover the omitted file"

    def test_out_of_workspace_results_do_not_consume_scan_budget(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A match resolving outside the workspace is dropped before charging.

        The ceiling bounds scan time; candidates the workspace filter
        discards must not consume it, or links pointing outward starve
        in-workspace matches of their budget.
        """
        shared = tmp_path / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "o.txt").write_text("x", encoding="utf-8")
        try:
            (shared / "alink").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        (shared / "bgood.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        component = _make_component(tmp_path, monkeypatch)
        monkeypatch.setattr(filesystem_module, "GLOB_SCAN_CEILING", 1)

        result = component._glob_search("*")

        assert result.get("status") == "ok", result
        assert result["truncated"] is False, "an out-of-workspace candidate consumed the only scan slot"
        assert "bgood.txt" in result["matches"]
        assert not any(Path(m).name == "o.txt" for m in result["matches"]), (
            "matches resolving outside the workspace must be filtered"
        )

    def test_out_of_workspace_directory_still_descends_for_nested_links(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An outside directory is never pruned before descending.

        Filtering outside results must not become pruning outside
        directories: a nested symlink can resolve back inside the
        workspace, and matches behind it stay eligible.
        """
        shared = tmp_path / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        (shared / "inner.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        outside = tmp_path / "outside"
        outside.mkdir()
        try:
            (shared / "alink").symlink_to(outside, target_is_directory=True)
            (outside / "back").symlink_to(shared / "inner.txt")
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        component = _make_component(tmp_path, monkeypatch)

        result = component._glob_search("alink/*")

        assert result.get("status") == "ok", result
        assert result["truncated"] is False
        assert "inner.txt" in result["matches"], "a nested link resolving back inside the workspace must stay eligible"

    def test_dedup_set_skips_outside_workspace_candidates(self, tmp_path: Path) -> None:
        """`seen` must not track candidates the consumer drops anyway.

        Outside results are filtered out without consuming scan budget, so
        storing them in the walker's dedup set would let a symlink to a
        large external tree grow it without bound. In-workspace candidates
        still join the set, and outside candidates are still yielded --
        only traversal is unchanged; the consumer drops them as before.
        """
        shared = tmp_path / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        (shared / "notes.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "g1.txt").write_text(BENIGN_TEXT, encoding="utf-8")
        try:
            (shared / "link").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        root_resolved = shared.resolve()

        gen = filesystem_module._iter_glob_candidates(shared, ("*",), set(), root_resolved)
        yielded = [next(gen), next(gen)]

        assert gen.gi_frame is not None, "expected two top-level candidates"
        seen = gen.gi_frame.f_locals["seen"]
        assert all(isinstance(key, str) for key in seen), "seen keys the exact lexical spelling"
        assert any(Path(key).name == "notes.txt" for key in seen), "in-workspace candidates must stay deduplicated"
        outside_seen = [key for key in seen if not Path(key).resolve().is_relative_to(root_resolved)]
        assert outside_seen == [], f"outside candidates stored in seen: {outside_seen}"
        yielded_outside = [p for p in yielded if not p.resolve().is_relative_to(root_resolved)]
        assert yielded_outside, "outside traversal must be unchanged"


class TestGlobEquivalenceWithNativePathlib:
    """The pruned walker must return exactly what native ``Path.glob`` returns.

    Non-``**`` segments are delegated to pathlib one segment at a time, so
    this guards the hand-written ``**`` expansion (pruning, zero-width
    matches, final-``**`` file yield, dedup) against drift on the running
    Python version. Expected results are computed by calling native
    ``Path.glob`` directly and applying the same post-filters the
    component applies. The tree includes monotonicity traps: directories
    whose own name matches a credential rule but whose children do not
    (the walker must still descend), and a wholly denied ``.git`` subtree
    (the walker must prune it without changing the filtered result).
    """

    PATTERNS = [
        "*",
        "*.py",
        "notes.txt",
        "NOTES.TXT",
        "**",
        "**/*",
        "**/*.py",
        "**/",
        "*/",
        "sub/*",
        "sub/",
        "sub/**",
        "**/**",
        "s*b",
        "no*es.txt",
        "notes[.]txt",
        "**/deep/*",
        "UPPER.*",
        "**/b.py",
        "sub/*/c.py",
        "a/**",
    ]

    @pytest.fixture
    def rich_tree(self, sandbox: Path) -> Path:
        (sandbox / "UPPER.TXT").write_text("upper", encoding="utf-8")
        (sandbox / "a").mkdir()
        (sandbox / "a" / "leaf.txt").write_text("leaf", encoding="utf-8")
        deep = sandbox / "subdir" / "deep"
        deep.mkdir(parents=True)
        (deep / "c.py").write_text("c = 1\n", encoding="utf-8")
        (sandbox / "subdir" / "b.py").write_text("b = 1\n", encoding="utf-8")
        # Monotonicity traps: the directory names match a credential rule,
        # their children do not, so the walker must still descend.
        (sandbox / "id_rsa").mkdir()
        (sandbox / "id_rsa" / "notes2.txt").write_text("allowed child", encoding="utf-8")
        (sandbox / ".env").mkdir()
        (sandbox / ".env" / "inside.txt").write_text("allowed child", encoding="utf-8")
        # Wholly denied subtree: native glob walks it, the post-filter drops
        # all of it; the pruned walker must produce the same filtered set.
        (sandbox / ".git").mkdir()
        (sandbox / ".git" / "config").write_text("[core]", encoding="utf-8")
        objects = sandbox / ".git" / "objects"
        objects.mkdir()
        (objects / "pack.pack").write_text("bin", encoding="utf-8")
        return sandbox

    @pytest.mark.parametrize("pattern", PATTERNS)
    def test_matches_native_glob(self, component: FileSystemToolComponent, rich_tree: Path, pattern: str) -> None:
        root = rich_tree.resolve()
        expected: set[str] = set()
        for candidate in rich_tree.glob(pattern):
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root):
                continue
            relative = str(resolved.relative_to(root))
            if filesystem_module._check_deny_list(relative):
                continue
            expected.add(relative)

        result = component._glob_search(pattern)

        assert result.get("status") == "ok", result
        assert set(result["matches"]) == expected, (
            f"pattern {pattern!r}: pruned walker diverged from native Path.glob "
            f"(only in walker={sorted(set(result['matches']) - expected)}, "
            f"only in native={sorted(expected - set(result['matches']))})"
        )
        assert result["truncated"] is False, f"pattern {pattern!r} truncated on a tiny tree"

    def test_double_star_suffix_behaves_like_native(self, component: FileSystemToolComponent) -> None:
        # pathlib accepts ``x**`` from 3.13 onward (no matches); older
        # versions raise ValueError. The walker delegates, so it inherits
        # whatever the running interpreter does.
        if sys.version_info >= (3, 13):
            result = component._glob_search("x**")
            assert result.get("status") == "ok", result
            assert result["matches"] == []
        else:
            with pytest.raises(ValueError, match="Invalid pattern"):
                component._glob_search("x**")

    def test_trailing_separator_matches_python_310_semantics(
        self, component: FileSystemToolComponent, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """3.10 pathlib drops the trailing empty part, so ``*/`` also matches files.

        ``parse_parts`` on 3.10 filters empty segments, leaving the final
        selector non-``dironly``; the walker must append the empty part
        only on 3.11+, or it diverges from native 3.10 behaviour on a
        supported interpreter (lfx declares ``requires-python >=3.10``).
        """
        monkeypatch.setattr(sys, "version_info", (3, 10, 0, "final", 0))

        result = component._glob_search("*/")

        assert result.get("status") == "ok", result
        assert "notes.txt" in result["matches"], (
            "native 3.10 glob('*/') matches files; the walker appended the 3.11+ empty part unconditionally"
        )

    def test_absolute_pattern_raises_like_native_pathlib(self, component: FileSystemToolComponent) -> None:
        with pytest.raises(NotImplementedError, match="Non-relative"):
            component._glob_search("/*")
