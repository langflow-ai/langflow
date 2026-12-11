"""Sandboxed filesystem tool component exposing 5 file I/O tools to agents."""

from __future__ import annotations

import contextvars
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from lfx.components.files_and_knowledge._filesystem_isolation import (
    IsolationConfig,
    load_isolation_config,
)
from lfx.components.files_and_knowledge._filesystem_namespace import (
    compute_user_namespace,
    load_or_create_pepper,
)
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import BoolInput, StrInput
from lfx.io import Output
from lfx.schema.data import Data
from lfx.services.deps import get_settings_service

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from lfx.field_typing import Tool

# Sub-directory under <BASE> used when AUTO_LOGIN=True. Stays parallel to
# users/<hash>/ so flipping AUTO_LOGIN at deploy-time does not mix file trees.
SHARED_NAMESPACE = "shared"


# L2 binding atomicity: the binding check captures `user_id` once at the
# start of every tool invocation; subsequent reads of `_resolve_user_id`
# during the same call (in _validate_root, _validate_path, etc.) read this
# pinned value instead of re-resolving. Without this pin, a concurrent
# mutation of `self._user_id` between the binding check and the path
# resolution would let an attacker write into a foreign user's namespace
# while the check still passed for the original user.
_pinned_user_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_filesystem_pinned_user_id",
    default=None,
)


# Reserved on-disk segments inside every user namespace.
#
# `.lfsig` is the forward hook for an HMAC sidecar tree (L3 in the FS plan).
# `.components` is the storage location for user-generated component code
# (written by a privileged backend helper after Layer-2 code validation;
# read by the registry overlay so build_flow / search_components see the
# user's custom types). Allowing the agent's FS tools to touch either
# directory would either poison a security-critical namespace or let the
# agent plant arbitrary code into its own executable namespace.
#
# Kept as a singular constant for backwards-compat with prior message text
# ("Path component '.lfsig' is reserved") and as a tuple for the actual
# check — both names point at the same casefold set.
RESERVED_SEGMENT = ".lfsig"
RESERVED_SEGMENTS: tuple[str, ...] = (".lfsig", ".components")


def _default_config_dir() -> Path:
    """Pick a sensible config dir when no env var is set.

    Operators set ``LANGFLOW_FS_TOOL_BASE_DIR`` / ``LANGFLOW_FS_TOOL_PEPPER_PATH``
    explicitly in any real deployment; this fallback exists so the OSS desktop
    install just works without any setup.
    """
    return Path.home() / ".langflow" / "fs_tool"


MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024
BINARY_SNIFF_BYTES = 8 * 1024
GLOB_RESULT_LIMIT = 100
# Hard upper bound on the number of glob matches collected before truncation.
# Without scanning past `GLOB_RESULT_LIMIT`, the first big branch hit by
# `os.scandir` order fills the cap and entire nested branches are silently
# dropped (BUG-02 / T2-001). The ceiling bounds memory/time on pathological
# trees while leaving headroom to surface diverse branches to the agent.
GLOB_SCAN_CEILING = GLOB_RESULT_LIMIT * 10
GREP_LINE_LIMIT = 250
GREP_OUTPUT_MODES = ("files_with_matches", "content", "count")
# Hard ceiling on user-supplied regex pattern length. Long patterns are a
# common ReDoS vector and have no legitimate need against single text lines.
GREP_PATTERN_MAX_LEN = 1024
# Skip regex matching on lines longer than this — exponential backtracking
# requires non-trivial input length, and oversized lines tend to be data
# blobs (minified JS/JSON) rather than meaningful matches.
GREP_REGEX_LINE_MAX_LEN = 4096
# Cap on total lines scanned per file in regex mode, regardless of matches.
# Bounds the work even for benign-looking patterns on large files.
GREP_REGEX_LINES_PER_FILE = 50_000

# Heuristic ReDoS detector.
#
# Stdlib `re` has no native timeout; we cannot kill a runaway match because
# the engine holds the GIL. Instead we reject patterns whose structure makes
# catastrophic backtracking possible BEFORE compiling them.
#
# The classic ReDoS shape is a nested unbounded quantifier — a parenthesized
# group whose body is itself quantifiable, followed by an outer `+`/`*`/`{n,}`.
# Examples: `(a+)+`, `(a*)*`, `(.*)+`, `(\w+)+`, `(a|aa)+`. We reject any
# group that ends with `)+`/`)*`/`){n,}` AND whose body contains an
# unescaped quantifier (`+`, `*`, `{n,}`) or alternation (`|`).
#
# This is intentionally conservative — it rules out some safe patterns
# (`(ab)+` is fine; `(ab+)+` is not, but our rule rejects both). Users who
# need those patterns can rewrite without the outer quantifier. Trading a
# bit of expressiveness for a hard guarantee that no user pattern can
# DoS the worker.
_REDOS_GROUP = re.compile(
    r"""
    \(                          # outer group open
    (?:                         # body of the group:
        (?:\\.)                 #   - any escaped char (so \+ etc. don't trip us)
        | [^()]                 #   - or any non-paren char
    )*?
    (?:                         # ... that contains at least one of:
        (?<!\\)[+*]             #   unescaped + or *
        | (?<!\\)\{\d+,\d*\}    #   {n,} or {n,m}
        | (?<!\\)\|             #   alternation
    )
    (?:\\.|[^()])*              # ...followed by more body
    \)                          # outer group close
    [+*]                        # outer unbounded quantifier
    """,
    re.VERBOSE,
)


def _looks_like_redos(pattern: str) -> bool:
    """Return True if `pattern` matches a known catastrophic-backtracking shape."""
    return bool(_REDOS_GROUP.search(pattern))


# Windows portability rules (applied on every host OS so flows authored on
# macOS/Linux do not silently break when run on Windows). Pure-string checks.
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
# Note: ':' is NOT included — drive letters (C:) are valid; bare ':' inside a
# basename will be caught by the OS at write time anyway.
_WINDOWS_FORBIDDEN_CHARS = frozenset('<>"|?*')

# Deny-list: even when a path lies inside `root_path`, refuse access to
# basenames or path components that match well-known credential / secret
# patterns. This is the "default-deny inside an allowed root" pattern from
# Claude Code Sandboxing — it limits the blast radius of a flow author who
# misconfigures `root_path` to cover $HOME or the project root. Pure-string
# checks; runs before any I/O so the agent never observes the file's
# existence, contents, or absence-vs-denied distinction beyond the error
# string itself.
#
# Match semantics (all case-insensitive):
#   * literals — exact basename match (e.g. `.env`, `.netrc`)
#   * prefixes — basename startswith (e.g. `id_rsa`, `id_rsa.pub`, `id_ed25519`)
#   * suffixes — basename endswith (e.g. `cert.pem`, `private.key`)
#   * fragments — any path component equals the fragment, including the
#     basename (e.g. `.ssh/`, `.aws/config`, or a bare `.ssh` request). Matching
#     the basename too prevents requesting a protected directory directly (which
#     would leak its existence) and stops a `**/*` glob from returning the
#     protected directory entry itself even when its children are filtered.
_DENY_BASENAME_LITERALS = frozenset({".env", ".netrc", ".pgpass", ".htpasswd", "authorized_keys"})
_DENY_BASENAME_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials")
_DENY_BASENAME_SUFFIXES = (".pem", ".key", ".pfx", ".p12")
_DENY_PATH_FRAGMENTS = frozenset({".ssh", ".aws", ".gnupg", ".docker", ".kube", ".git"})

# Casefolded lookup for the reserved segments (`.lfsig` integrity hook,
# `.components` registered-user-component store). Both entry points into
# the filesystem go through `_check_deny_list`: caller-supplied paths in
# `_validate_path` and files found by a directory walk in `_glob_search`
# and `_grep_search`. One check in one place, so a segment added to
# `RESERVED_SEGMENTS` is covered everywhere.
_CANONICAL_RESERVED: dict[str, str] = {seg.casefold(): seg for seg in RESERVED_SEGMENTS}


def _path_parts(path: str) -> tuple[str, ...]:
    r"""Split ``path`` into components using this platform's separators.

    Windows separates on both ``/`` and ``\``; POSIX allows a literal
    backslash inside a name, so splitting on it there would turn a
    directory named ``x\.components`` into the reserved ``.components``
    segment and hide benign files from glob, grep, and read_file alike.
    """
    if os.name == "nt":
        return PureWindowsPath(path).parts
    return PurePosixPath(path).parts


def _reserved_segment_error(path: str) -> str | None:
    """Return the reservation error if any path component is reserved.

    Compare case-insensitively: APFS and NTFS resolve ``.LFSIG`` to the
    same directory as ``.lfsig``, so a case-sensitive equality check lets
    uppercase variants slip past the reservation on those filesystems.
    ``casefold`` is the locale-aware lowercase used for caseless string
    comparison, broader than ``.lower()``. Error messages surface the
    canonical segment name (with leading dot) so they stay stable across
    modes and OSes ("Path component '.lfsig' is reserved").
    """
    for part in _path_parts(path):
        canonical = _CANONICAL_RESERVED.get(part.casefold())
        if canonical is not None:
            return f"Path component {canonical!r} is reserved"
    return None


def _check_deny_list(path: str) -> str | None:
    # Check the reservation first: `.lfsig` / `.components` must be
    # unreachable from the public tool surface, and this runs for both
    # caller-supplied paths and walk-discovered files (issue #16788: glob
    # and grep used to return reserved files that read_file refused,
    # because the walk side only consulted the credential rules).
    if reserved_error := _reserved_segment_error(path):
        return reserved_error
    parts = _path_parts(path)
    if not parts:
        return None
    *directories, basename = parts
    folded = basename.casefold()
    if folded in _DENY_PATH_FRAGMENTS:
        return f"Access to {basename!r} is denied: name matches a protected directory"
    if (
        folded in _DENY_BASENAME_LITERALS
        or folded.startswith(_DENY_BASENAME_PREFIXES)
        or folded.endswith(_DENY_BASENAME_SUFFIXES)
    ):
        return f"Access to {basename!r} is denied: filename matches a protected credential pattern"
    for segment in directories:
        if segment.casefold() in _DENY_PATH_FRAGMENTS:
            return f"Access to {path!r} is denied: path contains protected directory {segment!r}"
    return None


def _subtree_denied(rel: str) -> bool:
    """True when every path under the directory ``rel`` is denied anyway.

    Skipping a directory during a walk is only safe when the denial rule is
    monotone under path extension: whatever segment made ``rel`` denied
    stays present in every child path, so ``_check_deny_list`` rejects the
    whole subtree. The reservation (``.lfsig`` / ``.components``) and the
    protected-directory fragments (``.ssh``, ``.git``, ...) examine every
    path component and are monotone. The credential rules (``id_rsa*``,
    ``*.pem``, ``.env``, ...) inspect only the final component: a directory
    named ``id_rsa`` may hold allowed files (``id_rsa/notes.txt`` passes
    ``_check_deny_list`` today), so it must still be walked with each file
    filtered on its own. Pruning a directory implies ``_check_deny_list``
    rejects that directory too, so a pruned entry can never be a missed
    match.
    """
    if _reserved_segment_error(rel):
        return True
    return any(part.casefold() in _DENY_PATH_FRAGMENTS for part in _path_parts(rel))


def _iter_glob_candidates(
    base: Path,
    pattern_parts: tuple[str, ...],
    completed_branches: set[str],
    root_resolved: Path,
) -> Iterator[Path]:
    """Yield ``base.glob(pattern)`` equivalents while pruning denied subtrees.

    Non-``**`` segments are matched by native ``pathlib`` one segment at a
    time (``parent.glob(seg)``), so case rules, error behaviour and result
    spellings stay identical to ``Path.glob`` on every supported Python
    version. Only the ``**`` expansion is implemented here: native
    ``Path.glob`` cannot skip a directory once it starts walking, so a
    large denied tree (``.git`` with thousands of entries) consumed the
    whole ``GLOB_SCAN_CEILING`` budget before any benign file was reached
    (review of #16788). The expansion walks directories lazily (zero-width
    match first, then descend, matching native yield order), never follows
    symlinks (``Path.walk`` / ``**`` semantics), and descends only into
    subtrees ``_subtree_denied`` does not wholly deny. A directory whose
    resolved path is wholly denied (a symlink aliasing ``.components``,
    say) is skipped too, before its children consume ``GLOB_SCAN_CEILING``.
    Every path native
    would deny is either still yielded here (the enforcement point stays
    ``_check_deny_list`` in the caller) or provably denied as a whole
    subtree, so filtering the yielded paths reproduces native
    ``Path.glob`` exactly. ``completed_branches`` records a top-level
    branch name once its enumeration finishes, so an exhausted scan can
    name every branch it left unfinished: never entered, or entered and
    abandoned part-way.
    """
    # Keyed by exact lexical spelling, not ``Path`` equality: on Windows
    # ``Path("Report.txt") == Path("report.txt")``, and a case-sensitive
    # volume can hold both, so a Path-keyed set would silently drop the
    # second spelling. Distinct spellings reach the collector; repeated
    # visits to the same spelling are suppressed.
    seen: set[str] = set()

    def walk(parent: Path, brel: str, segs: tuple[str, ...]) -> Iterator[Path]:
        if not segs or segs[0] == "":
            # Terminating selector: the directory itself (zero-width ``**``,
            # and on 3.11+ trailing-separator patterns, end here in native
            # pathlib).
            yield parent
            return
        seg = segs[0]
        if seg != "**":
            # Single-segment pattern: delegate matching to native pathlib so
            # every per-version quirk (case rules, ``x**`` errors, result
            # spelling) is pathlib's own.
            is_last = len(segs) == 1
            for match in parent.glob(seg):
                if is_last:
                    yield match
                    continue
                try:
                    if not match.is_dir():
                        continue
                except OSError:
                    continue
                match_brel = f"{brel}/{match.name}" if brel else match.name
                if _subtree_denied(match_brel):
                    continue
                try:
                    resolved_dir = match.resolve()
                except OSError:
                    continue
                # A symlink with an innocuous name can alias a denied
                # subtree (``pub -> .components``). Its children resolve
                # into that subtree and would be dropped by the caller's
                # filter anyway, but only after each one consumed a
                # GLOB_SCAN_CEILING slot. The monotone predicate is
                # deliberate: a directory whose own name matches a
                # credential rule (``id_rsa``) may still hold allowed
                # children, so the full deny-list must not prune it.
                if resolved_dir.is_relative_to(root_resolved) and _subtree_denied(
                    str(resolved_dir.relative_to(root_resolved))
                ):
                    continue
                yield from walk(match, match_brel, segs[1:])
                if brel == "" and pattern_parts[0] != "**":
                    # Top-level branch fully enumerated: a later ceiling hit
                    # must not report it as unfinished. Skipped when a
                    # leading ``**`` owns the branch: its zero-width pass
                    # only covers the shallow selector, and the outer
                    # recursive walk records completion after it returns.
                    completed_branches.add(match.name)
            return
        rest = segs[1:]
        while rest and rest[0] == "**":
            rest = rest[1:]  # collapse adjacent ``**`` segments like pathlib
        # Zero-width match: continue from the current directory first, so
        # matches under this directory are yielded before descending, the
        # same order native pathlib produces.
        yield from walk(parent, brel, rest)
        try:
            with os.scandir(parent) as scanner:
                entries = list(scanner)
        except OSError:
            return  # pathlib swallows scandir errors the same way
        final = not rest
        for entry in entries:
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            child = parent / entry.name
            child_brel = f"{brel}/{entry.name}" if brel else entry.name
            if is_dir:
                if _subtree_denied(child_brel):
                    if final:
                        # Native ``**`` yields the denied directory itself;
                        # the caller's deny-list drops it. Its contents are
                        # wholly denied, so not yielding them changes
                        # nothing after the filter.
                        yield child
                    continue
                yield from walk(child, child_brel, segs)
                if brel == "":
                    # Top-level branch fully enumerated: a later ceiling hit
                    # must not report it as unfinished.
                    completed_branches.add(entry.name)
            elif final and sys.version_info >= (3, 13):
                # Python 3.13+ pathlib yields files from a trailing ``**``;
                # 3.12 and earlier yield directories only.
                yield child

    for candidate in walk(base, "", pattern_parts):
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = None
        # Only candidates the consumer can keep join the dedup set: outside
        # results are dropped without charging, so storing them would let a
        # link to a large external tree grow `seen` without bound.
        # Unresolvable candidates stay (the consumer charges them like
        # in-workspace ones); duplicates of outside candidates are simply
        # yielded again and dropped again.
        if resolved is None or resolved.is_relative_to(root_resolved):
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
        yield candidate


def _unsearched_branches(
    base: Path, pattern_parts: tuple[str, ...], completed: set[str], root_resolved: Path
) -> list[str]:
    """Top-level directories of ``base`` that an exhausted scan did not finish.

    Reported inside ``truncated_branches`` when ``GLOB_SCAN_CEILING`` stops
    the walk, so a truncated answer names what it skipped instead of
    silently omitting whole branches: the omitted-tail computation only
    knows branches whose matches were charged and then dropped, a ceiling
    hit can happen before any candidate from a branch is charged, and it
    can also stop inside a branch that was already entered (a wall of
    denied credential-shaped files, say), leaving unsearched files there.
    Only directories are listed (a file cannot be a glob base), denied
    subtrees are skipped (retrying them would only return the deny error),
    branches the walk finished are skipped, and directories the pattern's
    first segment cannot match would be noise. Directory eligibility
    mirrors the walker: symlinks are followed (a non-``**`` segment
    descends through them), and a symlink aliasing a denied subtree is
    skipped on its resolved path. Credential-shaped names such as
    ``id_rsa`` are still listed even though ``_validate_path`` denies
    them as ``path`` bases: their children are allowed and may hold the
    omitted matches, so the recovery for those hints is narrowing
    ``pattern`` from the workspace root, not ``path=<hint>``.
    """
    if not pattern_parts:
        return []
    first = "**" if pattern_parts[0] == "" else pattern_parts[0]
    candidates: list[str] = []
    try:
        if first == "**":
            # Every top-level directory is reachable: ``**`` matches each.
            with os.scandir(base) as scanner:
                selector: Iterable[Path] = [base / entry.name for entry in scanner]
        else:
            # Native selection decides branch eligibility, exactly like the
            # walker: ``fnmatch`` disagrees with ``Path.glob`` on
            # case-insensitive volumes (``Docs`` vs ``docs``), which could
            # hide an unfinished branch or re-list a completed one. Consume
            # the selector directly instead of pre-collecting every match:
            # only directories can be branches, so files it yields are
            # skipped one at a time rather than materialized into a name set.
            selector = base.glob(first)
        for match in selector:
            try:
                if not match.is_dir():
                    continue
            except OSError:
                continue
            name = match.name
            if name in completed or _subtree_denied(name):
                continue
            try:
                resolved = match.resolve()
            except OSError:
                continue
            if resolved.is_relative_to(root_resolved) and _subtree_denied(str(resolved.relative_to(root_resolved))):
                continue
            candidates.append(name)
    except (OSError, ValueError):
        return []
    # No cap: slicing to GLOB_RESULT_LIMIT would silently drop hints when
    # more than that many branches are unsearched, recreating the silent
    # omission this signal exists to prevent. The match-result limit stays
    # separate; the omitted-tail branch set below is uncapped the same way.
    return sorted(candidates)


def _looks_binary(head: bytes) -> bool:
    return b"\x00" in head


def _check_hardlink(candidate: Path) -> str | None:
    """Return an error string when ``candidate`` is a multi-hardlink file.

    Why we refuse multi-hardlink files: an attacker with write access to a
    location outside the sandbox can pre-create an extra hardlink pointing
    at a sandbox path. Subsequent writes through the sandbox name then
    also clobber the external name, defeating the boundary. There is no
    legitimate flow that depends on a multi-link inode inside the
    sandbox, so refusing fails closed.

    Restricted to **regular files**: directories on POSIX always have
    ``st_nlink >= 2`` (`.`, plus one per subdirectory entry), so checking
    them would refuse every nested path. Symlinks fall through to the
    boundary check and the no-follow helpers. Non-existent paths return
    ``None`` — creation is handled by the O_NOFOLLOW write helper.
    """
    try:
        st = os.lstat(candidate)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"Cannot stat path: {exc.strerror or exc}"
    import stat as _stat_module

    if _stat_module.S_ISREG(st.st_mode) and st.st_nlink > 1:
        return f"Refusing to operate on multi-hardlink file (nlink={st.st_nlink})"
    return None


def _write_bytes_no_follow(target: Path, data: bytes) -> None:
    """Write ``data`` to ``target`` without following symlinks.

    Uses ``O_NOFOLLOW`` on POSIX so that any symlink at ``target`` —
    including one created by a concurrent process between path
    validation and this open — raises ``ELOOP`` and fails the write
    closed. On Windows the flag is unavailable; we lstat and refuse if
    the target is already a symlink (best-effort against the non-racy
    attacker).

    The file is created with mode 0600 so that, even on shared hosts,
    other users cannot read it without explicit operator action.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    elif target.is_symlink():  # pragma: no cover — Windows-only branch
        msg = f"Refusing to write through symlink: {target}"
        raise PermissionError(msg)
    fd = os.open(str(target), flags, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def _read_bytes_no_follow(target: Path) -> bytes:
    """Read the entire file at ``target`` without following symlinks.

    Same TOCTOU rationale as ``_write_bytes_no_follow``: with
    ``O_NOFOLLOW`` the open fails if a symlink was substituted between
    path validation and this read. Reads up to ``MAX_FILE_SIZE_BYTES``
    in a single syscall — the caller has already enforced the cap via
    ``stat().st_size`` checks.
    """
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    elif target.is_symlink():  # pragma: no cover — Windows-only branch
        msg = f"Refusing to read through symlink: {target}"
        raise PermissionError(msg)
    fd = os.open(str(target), flags)
    try:
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1 << 20)  # 1 MiB per syscall
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read_head_no_follow(target: Path, n: int) -> bytes:
    """Read the first ``n`` bytes of ``target`` without following symlinks.

    Used for the binary-content sniff before deciding whether a file is
    safe to surface as text — the same TOCTOU defence applies.
    """
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    elif target.is_symlink():  # pragma: no cover — Windows-only branch
        msg = f"Refusing to read through symlink: {target}"
        raise PermissionError(msg)
    fd = os.open(str(target), flags)
    try:
        return os.read(fd, n)
    finally:
        os.close(fd)


def _check_windows_portability(path: str) -> str | None:
    """Return a human-readable error if the path has Windows-portability issues.

    Why we run this on every host: paths that work on macOS/Linux can silently
    fail on Windows (reserved names, forbidden characters, trailing dot/space
    silently stripped by the OS). The agent should see the same structured
    error regardless of where the flow runs.
    """
    # Use PureWindowsPath to parse separators consistently — it splits on both
    # `/` and `\` and exposes drive markers as components ending in '\'.
    for component in PureWindowsPath(path).parts:
        # Skip root markers ('\\', '/', 'C:\\') and relative markers ('.', '..')
        if component.endswith(("\\", "/")) or component in (".", ".."):
            continue
        # Reserved name (case-insensitive, with or without extension).
        stem = component.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            return f"Path component {component!r} is a Windows reserved name"
        # Forbidden characters in basename.
        bad = sorted(set(component) & _WINDOWS_FORBIDDEN_CHARS)
        if bad:
            return f"Path component {component!r} contains forbidden character(s): {bad}"
        # Trailing dot or space — Windows silently strips them.
        if component != component.rstrip(". "):
            return f"Path component {component!r} has trailing dot or space (silently stripped on Windows)"
    return None


class _ReadFileArgs(BaseModel):
    path: str = Field(..., description="Path to the file, relative to the sandbox root.")
    offset: int | None = Field(default=None, description="1-based line number to start reading from.")
    limit: int | None = Field(default=None, description="Maximum number of lines to return.")


class _WriteFileArgs(BaseModel):
    path: str = Field(..., description="Path to the file, relative to the sandbox root.")
    content: str = Field(..., description="Text content to write. Overwrites existing file.")


class _EditFileArgs(BaseModel):
    path: str = Field(..., description="Path to the file, relative to the sandbox root.")
    old_string: str = Field(..., description="Exact string to replace.")
    new_string: str = Field(..., description="Replacement string.")
    replace_all: bool = Field(default=False, description="Replace every occurrence instead of failing on ambiguity.")


class _GlobSearchArgs(BaseModel):
    pattern: str = Field(..., description="Glob pattern, e.g. '**/*.py'.")
    path: str | None = Field(default=None, description="Optional sub-directory to scope the search.")


class _GrepSearchArgs(BaseModel):
    pattern: str = Field(..., description="Pattern to match against file contents (literal substring by default).")
    path: str | None = Field(default=None, description="Optional file or directory to scope the search.")
    glob: str | None = Field(default=None, description="Optional glob filter, e.g. '*.py'.")
    case_insensitive: bool = Field(default=False, description="If true, the pattern is matched case-insensitively.")
    output_mode: str = Field(
        default="files_with_matches",
        description="One of 'files_with_matches', 'content', 'count'.",
    )
    is_regex: bool = Field(
        default=False,
        description=(
            "Treat `pattern` as a Python regex. Disabled by default — when enabled, "
            "patterns are validated against catastrophic-backtracking shapes "
            "(rejecting e.g. `(a+)+` or `(.*)*`) and oversized lines are skipped."
        ),
    )


class FileSystemToolComponent(Component):
    display_name = "File System"
    description = "Sandboxed filesystem access for agents."
    icon = "folder"
    name = "FileSystemTool"

    # Enables the "Tool Mode" toggle on the node header. When ON the framework
    # calls _get_tools() and emits a Toolset output that connects to an Agent's
    # "Tools" handle. When OFF, the JSON metadata output is the only handle.
    add_tool_output = True

    inputs = [
        StrInput(
            name="root_path",
            display_name="Workspace Sub-path",
            required=False,
            value="",
            info=(
                "Sub-folder inside your sandboxed workspace. Leave empty to use the "
                "root of the workspace.\n\n"
                "Resolves under <BASE_DIR>/shared/<sub_path>/ when AUTO_LOGIN=True "
                "(single-user / desktop) or under <BASE_DIR>/users/<your-namespace>/<sub_path>/ "
                "when AUTO_LOGIN=False (multi-user, per-user isolation). "
                "BASE_DIR is operator-controlled via LANGFLOW_FS_TOOL_BASE_DIR."
            ),
        ),
        BoolInput(
            name="read_only",
            display_name="Read Only",
            value=False,
            advanced=True,
            info="If true, write and edit operations are disabled.",
        ),
        # Synthetic hidden input. Exists ONLY to make the "Tool Mode" toggle
        # appear on the node header — see frontend rule in
        # `src/frontend/src/CustomNodes/helpers/parameter-filtering.ts :: isHidden`
        # and the backend gate in `src/lfx/src/lfx/template/utils.py` (toggle
        # visibility = `any(input.tool_mode for input in inputs)`).
        # `show=False` keeps it hidden from the config UI; `tool_mode=True`
        # would otherwise hide a real input in tool mode (see same isHidden
        # rule), so we keep root_path / read_only WITHOUT tool_mode=True so
        # they remain user-editable when the toggle is on. _get_tools() ignores
        # this field — each StructuredTool has its own per-operation schema.
        StrInput(
            name="tool_mode_trigger",
            display_name="",
            show=False,
            tool_mode=True,
            required=False,
        ),
    ]

    outputs = [
        Output(
            display_name="JSON",
            name="metadata",
            method="build_metadata",
            types=["Data"],
        ),
    ]

    def build_metadata(self) -> Data:
        """Return introspective metadata about the sandbox. No file I/O.

        Surfaces the live AUTO_LOGIN-driven layout so flow authors can see
        whether per-user scoping is active and where their files actually land
        without needing to grep env vars.
        """
        registered = ["read_file", "glob_search", "grep_search"]
        if not self.read_only:
            registered.extend(["write_file", "edit_file"])

        auto_login = self._resolve_auto_login()
        user_id = self._resolve_user_id()
        if self._uses_shared_workspace():
            mode = "shared"
        elif user_id:
            mode = "isolated"
        else:
            mode = "refused"

        # Best-effort effective_root resolution. We never raise from metadata —
        # if the policy refuses the call (AUTO_LOGIN=False without user_id,
        # unwritable BASE_DIR, etc.) we surface the reason instead of crashing
        # the node preview / Agent build pipeline.
        effective_root: str | None
        resolution_error: str | None = None
        try:
            effective_root = str(self._validate_root())
        except Exception as exc:  # noqa: BLE001 — metadata must never raise
            effective_root = None
            resolution_error = str(exc) or exc.__class__.__name__

        return Data(
            data={
                "root_path": self.root_path,
                "read_only": bool(self.read_only),
                "tools_registered": registered,
                "auto_login": auto_login,
                "mode": mode,
                "effective_root": effective_root,
                "resolution_error": resolution_error,
            }
        )

    async def _get_tools(self) -> list[Tool]:
        """Tool Mode entrypoint. Called by Component.to_toolkit()."""
        # Capture the bound user_id ONCE per build. Each StructuredTool closure
        # below re-checks the live ``self._user_id`` against this value at call
        # time, so a tool issued for user A cannot be invoked after the
        # component has been reused for user B (defense for L2 in the plan).
        bound_user_id = self._resolve_user_id()
        tools: list[Tool] = [
            self._make_read_tool(bound_user_id=bound_user_id),
            self._make_glob_tool(bound_user_id=bound_user_id),
            self._make_grep_tool(bound_user_id=bound_user_id),
        ]
        if not self.read_only:
            tools.append(self._make_write_tool(bound_user_id=bound_user_id))
            tools.append(self._make_edit_tool(bound_user_id=bound_user_id))
        return tools

    def _user_binding_error(self, bound_user_id: str | None) -> dict | None:
        """Return a structured error dict if the live user_id has shifted.

        In shared mode (AUTO_LOGIN=True) user_id is not part of the security
        boundary, so the binding check is a no-op. In isolated mode we compare
        the captured user_id to the live one and refuse if they diverge —
        defends against a worker pool reusing one component instance across
        sessions for different users.
        """
        _, err = self._user_binding_check(bound_user_id)
        return err

    def _user_binding_check(self, bound_user_id: str | None) -> tuple[str | None, dict | None]:
        """Atomic capture of the user_id for the current invocation.

        Returns ``(captured_user_id, error_or_none)``. The captured value is
        the SINGLE read of ``_resolve_user_id`` for this call; downstream
        path-resolution code MUST reuse it (via the ContextVar pin) instead
        of reading again — otherwise a mid-call mutation of ``self._user_id``
        would let a write land in a different user's namespace while this
        check still passed for the original user.
        """
        # When force_isolation is set, every invocation MUST carry the user_id
        # that was captured at binding time — AUTO_LOGIN does not relax the
        # check here, otherwise the per-user root in _validate_root would be
        # reached with the wrong identity.
        if getattr(self, "_force_isolation", False):
            current = self._resolve_user_id()
            if current and current == bound_user_id:
                return current, None
            return None, {
                "error": (
                    "tool/user-id mismatch: this tool was bound to a different user session and cannot be reused"
                ),
            }
        if self._resolve_auto_login():
            return bound_user_id, None
        current = self._resolve_user_id()
        if current == bound_user_id:
            return current, None
        return None, {
            "error": ("tool/user-id mismatch: this tool was bound to a different user session and cannot be reused"),
        }

    def _make_read_tool(self, *, bound_user_id: str | None) -> StructuredTool:
        def _run(path: str, offset: int | None = None, limit: int | None = None) -> str:
            captured, err = self._user_binding_check(bound_user_id)
            if err is not None:
                return json.dumps(err)
            token = _pinned_user_id_var.set(captured)
            try:
                return json.dumps(self._read_file(path, offset=offset, limit=limit))
            finally:
                _pinned_user_id_var.reset(token)

        return StructuredTool.from_function(
            name="read_file",
            description=(
                "Read a text file from the sandboxed workspace. "
                "Returns content prefixed with line numbers plus metadata "
                "(total_lines, start_line, num_lines)."
            ),
            func=_run,
            args_schema=_ReadFileArgs,
            tags=["read_file"],
        )

    def _make_write_tool(self, *, bound_user_id: str | None) -> StructuredTool:
        def _run(path: str, content: str) -> str:
            captured, err = self._user_binding_check(bound_user_id)
            if err is not None:
                return json.dumps(err)
            token = _pinned_user_id_var.set(captured)
            try:
                return json.dumps(self._write_file(path, content))
            finally:
                _pinned_user_id_var.reset(token)

        return StructuredTool.from_function(
            name="write_file",
            description="Create or overwrite a text file inside the sandboxed workspace.",
            func=_run,
            args_schema=_WriteFileArgs,
            tags=["write_file"],
        )

    def _make_edit_tool(self, *, bound_user_id: str | None) -> StructuredTool:
        def _run(path: str, old_string: str, new_string: str, *, replace_all: bool = False) -> str:
            captured, err = self._user_binding_check(bound_user_id)
            if err is not None:
                return json.dumps(err)
            token = _pinned_user_id_var.set(captured)
            try:
                return json.dumps(
                    self._edit_file(path, old_string=old_string, new_string=new_string, replace_all=replace_all)
                )
            finally:
                _pinned_user_id_var.reset(token)

        return StructuredTool.from_function(
            name="edit_file",
            description=(
                "Edit a text file by replacing an exact old_string with new_string. "
                "Fails on ambiguous matches unless replace_all=True."
            ),
            func=_run,
            args_schema=_EditFileArgs,
            tags=["edit_file"],
        )

    def _make_glob_tool(self, *, bound_user_id: str | None) -> StructuredTool:
        def _run(pattern: str, path: str | None = None) -> str:
            captured, err = self._user_binding_check(bound_user_id)
            if err is not None:
                return json.dumps(err)
            token = _pinned_user_id_var.set(captured)
            try:
                return json.dumps(self._glob_search(pattern, path=path))
            finally:
                _pinned_user_id_var.reset(token)

        return StructuredTool.from_function(
            name="glob_search",
            description=(
                "List files matching a glob pattern inside the sandboxed workspace. "
                f"Results are truncated at {GLOB_RESULT_LIMIT} entries; when truncated, "
                "`truncated_branches` names omitted branches to retry with `path=`; "
                "when retrying a branch, rebase `pattern` relative to it: drop the "
                "branch prefix from the pattern and narrow it further if needed (a "
                "pattern like `**/*.txt` already applies relative to the new scope "
                "and can be reused unchanged). The list can also name the search "
                "base itself, `.` for the workspace root, when the scan stopped "
                "inside it; retrying `.` with the same pattern repeats the same "
                "scan, so narrow `pattern` from the workspace root instead. Hints "
                "that cannot be used as `path` — credential-shaped names such as "
                "`id_rsa`, or branches that resolve outside the workspace — are "
                "recovered by narrowing `pattern` from the workspace root."
            ),
            func=_run,
            args_schema=_GlobSearchArgs,
            tags=["glob_search"],
        )

    def _make_grep_tool(self, *, bound_user_id: str | None) -> StructuredTool:
        def _run(
            pattern: str,
            path: str | None = None,
            glob: str | None = None,
            *,
            case_insensitive: bool = False,
            output_mode: str = "files_with_matches",
            is_regex: bool = False,
        ) -> str:
            captured, err = self._user_binding_check(bound_user_id)
            if err is not None:
                return json.dumps(err)
            token = _pinned_user_id_var.set(captured)
            try:
                return json.dumps(
                    self._grep_search(
                        pattern,
                        path=path,
                        glob=glob,
                        case_insensitive=case_insensitive,
                        output_mode=output_mode,
                        is_regex=is_regex,
                    )
                )
            finally:
                _pinned_user_id_var.reset(token)

        return StructuredTool.from_function(
            name="grep_search",
            description=(
                "Search file contents. Default is literal substring match (safe for any pattern); "
                "set is_regex=True to opt into Python regex. Patterns with nested unbounded "
                "quantifiers (e.g. (a+)+) are rejected to prevent catastrophic backtracking. "
                "output_mode: 'files_with_matches' (default), 'content', or 'count'. "
                f"Content mode is capped at {GREP_LINE_LIMIT} lines."
            ),
            func=_run,
            args_schema=_GrepSearchArgs,
            tags=["grep_search"],
        )

    def _resolve_user_id(self) -> str | None:
        """Best-effort lookup of the calling user's id.

        The Component base class populates ``_user_id`` during instantiation,
        and the property cascades to ``self.graph.user_id``. In tests there is
        no graph; in scheduled/anonymous runs there is no user_id at all. We
        treat all of those as "anonymous" — the isolation mode decides what to
        do with that information.

        Why we filter ``"none"`` / ``"null"``: Langflow's ``PlaceholderGraph``
        stringifies a missing user as ``"None"`` rather than the Python
        ``None`` value, so a naive truthiness check would mistake "no user" for
        a real user named "None" and create a spurious shared namespace.

        L2 binding atomicity: when a tool invocation is in progress, the
        pinned ContextVar value takes precedence so every read inside the
        same call sees the user_id captured at the binding check — even if
        ``self._user_id`` is mutated mid-call by a reused component instance.
        """
        pinned = _pinned_user_id_var.get()
        if pinned is not None:
            return pinned
        graph = getattr(self, "graph", None)
        candidates: list[object | None] = []
        # Serving-plane: an identified end user owns the files they write during their session, so
        # their id wins the sandbox namespace over the executing service account. None on editor /
        # anonymous / feature-off runs -> falls through to the SID exactly as before (strict BC).
        if graph is not None:
            candidates.append(getattr(graph, "end_user_id", None))
        candidates.append(getattr(self, "_user_id", None))
        if graph is not None:
            candidates.append(getattr(graph, "user_id", None))

        for value in candidates:
            if value is None:
                continue
            cleaned = str(value).strip()
            if not cleaned or cleaned.lower() in {"none", "null"}:
                continue
            return cleaned
        return None

    def _isolation_config(self) -> IsolationConfig:
        """Read the on-disk layout config from the environment on every call.

        Re-read intentionally: tests and live operators tweak env vars between
        runs; caching would create stale-config bugs that are painful to
        diagnose. The cost is a handful of dict lookups per tool call.
        """
        return load_isolation_config(env=os.environ, default_config_dir=_default_config_dir())

    def _resolve_auto_login(self) -> bool:
        """Return AUTO_LOGIN from the live settings service.

        Defaults to True when the settings service is unavailable (tests, very
        early bootstrap) — mirrors the platform-wide default and keeps the
        component usable in lightweight contexts. Tests can override this
        method per-instance to pin the desired mode.
        """
        try:
            settings_service = get_settings_service()
        except Exception:  # noqa: BLE001 — service registry may not be ready
            return True
        if settings_service is None:
            return True
        try:
            return bool(settings_service.auth_settings.AUTO_LOGIN)
        except AttributeError:
            return True

    def _uses_shared_workspace(self) -> bool:
        """Keep standalone synthetic identities stable without relaxing user isolation."""
        if getattr(self, "_force_isolation", False):
            return False
        if self._resolve_auto_login():
            return True
        graph = getattr(self, "graph", None)
        principal = getattr(graph, "execution_principal", None)
        generated_user = getattr(graph, "_headless_filesystem_user_id", None)
        return bool(
            generated_user
            and principal is not None
            and principal.kind == "headless_operator"
            and principal.family == "lfx_headless"
            and not getattr(graph, "end_user_id", None)
            and generated_user == graph.user_id == self._resolve_user_id()
        )

    def _validate_root(self) -> Path:
        """Resolve and authorize the effective sandbox root.

        Dispatch:
          - ``_force_isolation=True``    → <BASE>/users/<hash(user_id)>/<sub_path>
          - AUTO_LOGIN=True              → <BASE>/shared/<sub_path>
          - standalone synthetic user    → <BASE>/shared/<sub_path>
          - AUTO_LOGIN=False + user_id   → <BASE>/users/<hash(user_id)>/<sub_path>
          - any mode with no user_id     → PermissionError (caught by callers)

        ``_force_isolation`` exists for callers that carry an authenticated
        user identity and need per-user isolation regardless of the global
        AUTO_LOGIN flag (e.g. the agentic file router + the agent's write
        tools). It defaults to False so other call sites keep their current
        AUTO_LOGIN-driven behavior unchanged.
        """
        config = self._isolation_config()

        if getattr(self, "_force_isolation", False):
            user_id = self._resolve_user_id()
            if not user_id:
                msg = "FileSystemTool requires an authenticated user when _force_isolation is set"
                raise PermissionError(msg)
            return self._isolated_user_root(config=config, user_id=user_id)

        if self._uses_shared_workspace():
            return self._shared_root(config=config)

        user_id = self._resolve_user_id()
        if not user_id:
            msg = "FileSystemTool requires an authenticated user when AUTO_LOGIN=False"
            raise PermissionError(msg)
        return self._isolated_user_root(config=config, user_id=user_id)

    def _shared_root(self, *, config: IsolationConfig) -> Path:
        """Materialize ``<base>/shared/<sub_path>`` and verify the boundary.

        Why a fixed ``shared/`` prefix (and not just ``base_dir`` directly):
        keeps the on-disk layout symmetric with isolated mode (``users/<hash>/``)
        so flipping AUTO_LOGIN at deploy time never mixes the two trees.
        """
        shared_root = (config.base_dir / SHARED_NAMESPACE).resolve()
        try:
            shared_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            msg = (
                f"Cannot create shared workspace at {shared_root}: "
                f"{exc.strerror or exc}. "
                f"Check that LANGFLOW_FS_TOOL_BASE_DIR ({config.base_dir}) is writable "
                f"by the Langflow process user."
            )
            raise PermissionError(msg) from exc

        sub_raw = (self.root_path or "").strip()
        sub = sub_raw.lstrip("/\\")
        candidate = (shared_root / sub).resolve() if sub else shared_root
        if not candidate.is_relative_to(shared_root):
            msg = f"sub_path {self.root_path!r} escapes shared workspace"
            raise PermissionError(msg)
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            msg = f"Cannot create sub-path {candidate}: {exc.strerror or exc}"
            raise PermissionError(msg) from exc
        return candidate

    def _isolated_user_root(self, *, config: IsolationConfig, user_id: str) -> Path:
        """Materialize ``<base>/users/<hash(user_id)>/<sub_path>`` and verify the boundary."""
        try:
            pepper = load_or_create_pepper(config.pepper_path)
        except OSError as exc:
            msg = (
                f"Cannot access pepper file at {config.pepper_path}: "
                f"{exc.strerror or exc}. "
                f"Check that LANGFLOW_FS_TOOL_PEPPER_PATH points to a writable location."
            )
            raise PermissionError(msg) from exc
        namespace = compute_user_namespace(user_id, pepper=pepper)
        user_root = (config.base_dir / namespace).resolve()
        try:
            user_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            msg = (
                f"Cannot create user namespace at {user_root}: "
                f"{exc.strerror or exc}. "
                f"Check that LANGFLOW_FS_TOOL_BASE_DIR ({config.base_dir}) is writable "
                f"by the Langflow process user."
            )
            raise PermissionError(msg) from exc

        sub_raw = (self.root_path or "").strip()
        # Strip leading separators so absolute-looking sub_paths are pinned
        # under the user root rather than escaping to the host filesystem.
        sub = sub_raw.lstrip("/\\")
        candidate = (user_root / sub).resolve() if sub else user_root
        if not candidate.is_relative_to(user_root):
            msg = f"sub_path {self.root_path!r} escapes user namespace"
            raise PermissionError(msg)
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            msg = f"Cannot create sub-path {candidate}: {exc.strerror or exc}"
            raise PermissionError(msg) from exc
        return candidate

    def _validate_path(self, path: str) -> Path:
        """Resolve `path` relative to the sandbox root and reject any escape.

        Why raise: internal helper for control flow; each tool operation catches
        PermissionError and translates it into a structured error for the agent.
        """
        if "\x00" in path:
            msg = "Path contains NUL byte"
            raise PermissionError(msg)
        if portability_error := _check_windows_portability(path):
            raise PermissionError(portability_error)
        # Reserved segments (`.lfsig` integrity hook, `.components`
        # registered-user-component store) and the credential deny-list are
        # both enforced by `_check_deny_list` (reservation first), before
        # any I/O. Traversal is forbidden even for users with valid
        # credentials because the privilege model depends on these
        # directories being unreachable from the public tool surface. The
        # check runs again on the resolved path below, so a symlink with an
        # innocuous basename cannot alias a reserved target either.
        if deny_error := _check_deny_list(path):
            raise PermissionError(deny_error)
        root_resolved = self._validate_root()
        candidate = (root_resolved / path).resolve()
        if not candidate.is_relative_to(root_resolved):
            msg = f"Path escapes workspace boundary: {path}"
            raise PermissionError(msg)
        # Re-check the resolved name: a symlink with an innocuous basename can
        # alias a denied target that `.resolve()` has already followed.
        if deny_error := _check_deny_list(str(candidate.relative_to(root_resolved))):
            raise PermissionError(deny_error)
        if hardlink_error := _check_hardlink(candidate):
            raise PermissionError(hardlink_error)
        return candidate

    def _read_file(self, path: str, offset: int | None = None, limit: int | None = None) -> dict:
        try:
            resolved = self._validate_path(path)
        except PermissionError as exc:
            return {"error": str(exc), "path": path}

        if not resolved.exists():
            return {"error": f"File not found: {path}", "path": path}
        if resolved.is_dir():
            return {"error": f"Path is a directory, not a file: {path}", "path": path}

        try:
            size = resolved.stat().st_size
        except OSError as exc:
            return {"error": f"Cannot stat file: {exc.strerror or exc}", "path": path}
        if size > MAX_FILE_SIZE_BYTES:
            return {
                "error": f"File size {size} exceeds limit of {MAX_FILE_SIZE_BYTES} bytes",
                "path": path,
            }

        try:
            head = _read_head_no_follow(resolved, BINARY_SNIFF_BYTES)
        except OSError as exc:
            return {"error": f"Cannot read file: {exc.strerror or exc}", "path": path}
        if _looks_binary(head):
            return {"error": f"Refusing to read binary file: {path}", "path": path}

        try:
            text = _read_bytes_no_follow(resolved).decode("utf-8", errors="replace")
        except OSError as exc:
            return {"error": f"Cannot read file: {exc.strerror or exc}", "path": path}

        lines = text.splitlines()
        total = len(lines)
        start = offset if offset and offset > 0 else 1
        end = total if limit is None else min(total, start - 1 + limit)
        window = lines[start - 1 : end]
        numbered = "\n".join(f"{i:>6}→{line}" for i, line in enumerate(window, start=start))
        return {
            "status": "ok",
            "path": path,
            "content": numbered,
            "total_lines": total,
            "start_line": start,
            "num_lines": len(window),
        }

    def _write_file(self, path: str, content: str) -> dict:
        try:
            resolved = self._validate_path(path)
        except PermissionError as exc:
            return {"error": str(exc), "path": path}

        encoded = content.encode("utf-8")
        if len(encoded) > MAX_FILE_SIZE_BYTES:
            return {
                "error": f"Content size {len(encoded)} exceeds limit of {MAX_FILE_SIZE_BYTES} bytes",
                "path": path,
            }

        if resolved.is_dir():
            return {"error": f"Path is a directory, not a file: {path}", "path": path}
        # Auto-create missing parent directories. `_validate_path` has already
        # confirmed `resolved` lies inside the sandbox root, so every ancestor
        # of `resolved.parent` is also inside the root — `mkdir(parents=True)`
        # cannot escape the sandbox.
        try:
            resolved.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"error": f"Cannot create parent directory: {exc.strerror or exc}", "path": path}

        existed = resolved.exists()
        try:
            _write_bytes_no_follow(resolved, encoded)
        except OSError as exc:
            return {"error": f"Cannot write file: {exc.strerror or exc}", "path": path}

        return {
            "status": "updated" if existed else "created",
            "path": path,
            "bytes_written": len(encoded),
        }

    def _edit_file(
        self,
        path: str,
        old_string: str,
        new_string: str,
        *,
        replace_all: bool = False,
    ) -> dict:
        try:
            resolved = self._validate_path(path)
        except PermissionError as exc:
            return {"error": str(exc), "path": path}

        if not resolved.exists():
            return {"error": f"File not found: {path}", "path": path}
        if resolved.is_dir():
            return {"error": f"Path is a directory, not a file: {path}", "path": path}

        # Reject empty old_string outright. With `old_string=""`, str.replace
        # inserts new_string between every character (and at both ends),
        # producing roughly N*len(new_string) extra bytes — a small file plus
        # a large new_string can blow far past MAX_FILE_SIZE_BYTES before the
        # post-construction guard runs. Empty old_string also has no
        # well-defined semantics for "edit this exact match".
        if old_string == "":
            return {"error": "old_string must not be empty", "path": path}

        try:
            current = _read_bytes_no_follow(resolved).decode("utf-8", errors="replace")
        except OSError as exc:
            return {"error": f"Cannot read file: {exc.strerror or exc}", "path": path}

        occurrences = current.count(old_string)
        if occurrences == 0:
            return {"error": f"old_string not found in file: {path}", "path": path}
        if occurrences > 1 and not replace_all:
            return {
                "error": (
                    f"old_string is ambiguous: {occurrences} multiple matches in {path}. "
                    "Pass replace_all=True to replace every occurrence."
                ),
                "path": path,
                "matches": occurrences,
            }

        # Project the encoded size BEFORE building the replacement string.
        # str.replace allocates the full result up front, so a small file
        # with replace_all=True and a large new_string can balloon memory
        # before the post-allocation length check runs. UTF-8 byte counts are
        # exact (no estimation) so the projection is precise.
        old_bytes = len(old_string.encode("utf-8"))
        new_bytes = len(new_string.encode("utf-8"))
        current_bytes = len(current.encode("utf-8"))
        replacements_planned = occurrences if replace_all else 1
        projected_bytes = current_bytes + replacements_planned * (new_bytes - old_bytes)
        if projected_bytes > MAX_FILE_SIZE_BYTES:
            return {
                "error": (
                    f"Resulting content size {projected_bytes} would exceed limit of {MAX_FILE_SIZE_BYTES} bytes"
                ),
                "path": path,
            }

        updated = current.replace(old_string, new_string) if replace_all else current.replace(old_string, new_string, 1)
        encoded = updated.encode("utf-8")
        # Defensive re-check (should be unreachable given the projection above,
        # but keeps the original invariant explicit).
        if len(encoded) > MAX_FILE_SIZE_BYTES:
            return {
                "error": f"Resulting content size {len(encoded)} exceeds limit of {MAX_FILE_SIZE_BYTES} bytes",
                "path": path,
            }

        try:
            _write_bytes_no_follow(resolved, encoded)
        except OSError as exc:
            return {"error": f"Cannot write file: {exc.strerror or exc}", "path": path}

        return {
            "status": "ok",
            "path": path,
            "replacements": occurrences if replace_all else 1,
            "old_string": old_string,
            "new_string": new_string,
        }

    def _glob_search(self, pattern: str, path: str | None = None) -> dict:
        # Empty patterns make ``Path.glob`` raise ``ValueError`` instead of
        # returning an empty match list, which would propagate uncaught and
        # crash the agent. Surface a structured error instead.
        if not pattern or not pattern.strip():
            return {"error": "Pattern must not be empty", "pattern": pattern, "path": path}
        # Reject traversal segments in the pattern itself. Without this guard,
        # ``base.glob("../*")`` walks one directory up; one of the resulting
        # paths (``<base>/../<base_basename>``) resolves back to ``base`` and
        # is surfaced to the agent as ``"."`` — a silent, misleading hit.
        # ``PureWindowsPath`` splits on both ``/`` and ``\`` so the check
        # covers Windows-authored patterns as well.
        if any(part == ".." for part in PureWindowsPath(pattern).parts):
            return {
                "error": "Pattern must not contain '..' (path traversal not allowed)",
                "pattern": pattern,
                "path": path,
            }
        try:
            root_resolved = self._validate_root()
            base = self._validate_path(path) if path else root_resolved
        except PermissionError as exc:
            return {"error": str(exc), "pattern": pattern, "path": path}

        if not base.exists() or not base.is_dir():
            return {"error": f"Base path is not a directory: {path or '.'}", "pattern": pattern}

        # Split the pattern exactly as native pathlib does so the walker can
        # match segment by segment. Absolute patterns fail the way
        # ``Path.glob`` fails them; an empty part list (e.g. ``"."``) fails
        # the way 3.13+ pathlib fails it.
        pure_pattern = PureWindowsPath(pattern) if os.name == "nt" else PurePosixPath(pattern)
        if pure_pattern.drive or pure_pattern.root:
            msg = "Non-relative patterns are unsupported"
            raise NotImplementedError(msg)
        pattern_parts = tuple(pure_pattern.parts)
        separators = ("\\", "/") if os.name == "nt" else ("/",)
        if pattern[-1] in separators and sys.version_info >= (3, 11):
            # Native pathlib keeps a trailing separator as an empty part on
            # 3.11+ so ``sub/`` matches the directory ``sub`` itself. On
            # 3.10 ``parse_parts`` drops the empty segment, the selector
            # stays non-``dironly``, and ``*/`` matches files as well;
            # appending unconditionally would diverge from native 3.10.
            pattern_parts += ("",)
        if not pattern_parts:
            msg = f"Unacceptable pattern: {pattern!r}"
            raise ValueError(msg)
        # Validate every segment up-front the way native pathlib does.
        # Whether ``**`` inside a component (``x**``) is an error depends on
        # the pathlib version, and validating lazily let the walker return
        # ok/empty whenever an earlier directory was missing while the same
        # request raised once that directory existed. Probing each segment
        # against ``base`` builds the native selector, so the verdict and
        # its ValueError are pathlib's own on every version.
        for segment in pattern_parts:
            if not segment or segment == "**":
                continue
            try:
                next(iter(base.glob(segment)), None)
            except OSError:
                continue

        # Collect up to GLOB_SCAN_CEILING (>> GLOB_RESULT_LIMIT) so we can
        # surface diverse branches even when one directory dominates the
        # iteration order. See BUG-02 / T2-001.
        #
        # The ceiling counts every candidate the walk yields, including
        # entries the filters drop (denied, reserved, unresolvable). If
        # only kept matches counted, a denied tree would be walked in full
        # with nothing charged against the budget, and the bound would no
        # longer cap scan time on pathological trees. Results resolving
        # outside the workspace are the one exception: they are dropped
        # before charging, so links pointing outward cannot burn the budget;
        # time spent traversing outside-workspace trees is therefore not
        # capped by this ceiling. Directories are still descended, never
        # pruned for being outside: a nested link can resolve back inside
        # the workspace and stay eligible for matching. Wholly denied subtrees are pruned before
        # any candidate is yielded (see ``_iter_glob_candidates``), so their
        # entries are never charged; denied entries that still surface (a
        # denied directory the pattern names, a credential-shaped file) are
        # charged like any other candidate. An exhausted scan sets
        # `truncated` below even when few matches were kept, so a short walk
        # is never reported as a complete answer.
        collected: list[str] = []
        scanned = 0
        scan_exhausted = False
        # Top-level branch names (relative to `base`) whose enumeration
        # finished; an exhausted scan names the rest, covering branches
        # it never reached and branches it stopped part-way through.
        completed_branches: set[str] = set()
        for match in _iter_glob_candidates(base, pattern_parts, completed_branches, root_resolved):
            try:
                resolved_match = match.resolve()
            except OSError:
                resolved_match = None
            if resolved_match is not None and not resolved_match.is_relative_to(root_resolved):
                # Filtered before charging: an out-of-workspace result must
                # not consume scan budget.
                continue
            scanned += 1
            if scanned > GLOB_SCAN_CEILING:
                scan_exhausted = True
                break
            # The discovered name must be allowed too: a symlink named
            # `.components` (or `.lfsig`) resolving to an allowed target
            # must not surface through glob when read_file and grep reject
            # the discovered name. The lexical prune predicate mirrors the
            # walk's own dir-entry rule (reserved segments and denied path
            # fragments), so an alias is dropped exactly when the walk
            # would have pruned a directory with that name; credential
            # rules stay on the resolved path below, and aliases whose
            # lexical name and target are both allowed still match.
            try:
                discovered_rel = str(match.relative_to(root_resolved))
            except ValueError:
                discovered_rel = None
            if discovered_rel is not None and _subtree_denied(discovered_rel):
                continue
            if resolved_match is None:
                continue
            relative_match = str(resolved_match.relative_to(root_resolved))
            if _check_deny_list(relative_match):
                continue
            collected.append(relative_match)

        # Sort for cross-filesystem determinism, then truncate to the visible
        # cap. Emit `truncated_branches` so the agent has a non-silent signal:
        # top-level branches under `base` whose files appear in the omitted
        # tail. The agent can narrow with `path=<branch>` to recover them;
        # credential-shaped branch names (e.g. `id_rsa`) are denied as
        # `path` bases by design, so those are recovered by narrowing
        # `pattern` from the workspace root instead.
        collected.sort()
        truncated = scan_exhausted or len(collected) > GLOB_RESULT_LIMIT
        if truncated:
            omitted = collected[GLOB_RESULT_LIMIT:]
            matches = collected[:GLOB_RESULT_LIMIT]
            truncated_branches = sorted({Path(p).parts[0] for p in omitted if Path(p).parts})
        else:
            matches = collected
            truncated_branches = []
        if scan_exhausted:
            # An exhausted scan may have charged zero candidates from a whole
            # branch, or stopped part-way through one, so the omitted-tail
            # computation above knows nothing about it. Add the directories
            # the walk did not finish so the agent can retry with
            # `path=<branch>` instead of silently missing them. Hints are
            # spelled relative to the workspace root, the same namespace the
            # omitted-tail branches use, so a scoped search reports `sub/zbr`
            # rather than a bare `zbr` that would retry at the wrong place.
            # Credential-shaped names stay in the list (their children are
            # allowed and may hold the omitted matches) even though `path=`
            # denies them; the tool description points those retries at a
            # narrower `pattern` from the workspace root.
            unsearched = {
                str((base / name).relative_to(root_resolved))
                for name in _unsearched_branches(base, pattern_parts, completed_branches, root_resolved)
            }
            # The ceiling can also stop inside base's own entry list: a wall
            # of denied credential-shaped files before a later match leaves
            # that later file unyielded, and files are not directories, so
            # no branch hint names them. Listing the search base itself lets
            # the agent retry `path=<base>` with a narrower `pattern`, which
            # charges only the entries the narrowed pattern yields and so
            # steps over the wall.
            base_hint = str(base.relative_to(root_resolved)) or "."
            truncated_branches = sorted(set(truncated_branches) | unsearched | {base_hint})

        return {
            "status": "ok",
            "pattern": pattern,
            "matches": matches,
            "truncated": truncated,
            "truncated_branches": truncated_branches,
        }

    def _grep_search(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        case_insensitive: bool = False,
        output_mode: str = "files_with_matches",
        is_regex: bool = False,
    ) -> dict:
        if output_mode not in GREP_OUTPUT_MODES:
            return {
                "error": f"Invalid output_mode '{output_mode}'. Must be one of {GREP_OUTPUT_MODES}",
                "pattern": pattern,
            }

        # Build a per-line matcher. Default is a literal substring check —
        # safe for any user-supplied pattern. Regex is opt-in and is gated by
        # a static heuristic plus per-line/per-file caps. Stdlib `re` cannot
        # be cancelled (it holds the GIL), so prevention is the only viable
        # mitigation: reject pathological patterns at compile time and bound
        # the input we hand to the engine.
        if is_regex:
            if len(pattern) > GREP_PATTERN_MAX_LEN:
                return {
                    "error": (
                        f"Regex pattern exceeds {GREP_PATTERN_MAX_LEN} chars; "
                        "shorten it or use literal mode (is_regex=False)."
                    ),
                    "pattern": pattern,
                }
            if _looks_like_redos(pattern):
                return {
                    "error": (
                        "Regex pattern rejected: nested unbounded quantifier "
                        "(catastrophic-backtracking risk). Rewrite without an "
                        "outer +/* on a group that already contains +, *, {n,}, "
                        "or |, or use literal mode (is_regex=False)."
                    ),
                    "pattern": pattern,
                }
            try:
                flags = re.IGNORECASE if case_insensitive else 0
                regex = re.compile(pattern, flags)
            except re.error as exc:
                return {"error": f"Invalid regex pattern: {exc}", "pattern": pattern}

            def line_matches(line: str) -> bool:
                # Skip regex matching on oversized lines — they are usually
                # data blobs, and a long input is a prerequisite for most
                # practical exponential-backtracking attacks.
                if len(line) > GREP_REGEX_LINE_MAX_LEN:
                    return False
                return regex.search(line) is not None
        else:
            needle = pattern.lower() if case_insensitive else pattern

            def line_matches(line: str) -> bool:
                hay = line.lower() if case_insensitive else line
                return needle in hay

        try:
            root_resolved = self._validate_root()
            base = self._validate_path(path) if path else root_resolved
        except PermissionError as exc:
            return {"error": str(exc), "pattern": pattern, "path": path}

        if not base.exists():
            return {"error": f"Path does not exist: {path or '.'}", "pattern": pattern}

        targets = self._collect_grep_targets(base, glob)
        files_with_matches: list[str] = []
        content_matches: list[dict] = []
        count_matches: list[dict] = []
        line_budget = GREP_LINE_LIMIT
        truncated = False

        for file in targets:
            try:
                resolved_file = file.resolve()
            except OSError:
                continue
            if not resolved_file.is_relative_to(root_resolved):
                continue
            rel_path = str(resolved_file.relative_to(root_resolved))
            if _check_deny_list(rel_path):
                continue
            try:
                size = resolved_file.stat().st_size
            except OSError:
                continue
            if size > MAX_FILE_SIZE_BYTES:
                continue
            try:
                with resolved_file.open("rb") as fh:
                    head = fh.read(BINARY_SNIFF_BYTES)
            except OSError:
                continue
            if _looks_binary(head):
                continue
            try:
                text = resolved_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            per_file_count = 0
            matched_any = False
            for idx, line in enumerate(text.splitlines(), start=1):
                # Per-file scan cap (regex only — literal scans are O(n)).
                if is_regex and idx > GREP_REGEX_LINES_PER_FILE:
                    break
                if not line_matches(line):
                    continue
                matched_any = True
                per_file_count += 1
                if output_mode == "content":
                    if line_budget <= 0:
                        truncated = True
                        break
                    content_matches.append({"path": rel_path, "line_number": idx, "line": line})
                    line_budget -= 1

            if matched_any:
                files_with_matches.append(rel_path)
                if output_mode == "count":
                    count_matches.append({"path": rel_path, "count": per_file_count})

            if output_mode == "content" and truncated:
                break

        if output_mode == "files_with_matches":
            matches: list = files_with_matches
        elif output_mode == "content":
            matches = content_matches
        else:  # count
            matches = count_matches

        return {
            "status": "ok",
            "pattern": pattern,
            "output_mode": output_mode,
            "matches": matches,
            "truncated": truncated,
        }

    def _collect_grep_targets(self, base: Path, glob: str | None) -> list[Path]:
        if base.is_file():
            return [base]
        # Drop denied/reserved entries during collection as defense in
        # depth; `_grep_search` re-checks each resolved path against the
        # root before opening it. `base` already passed `_validate_path`,
        # so its components contain no denied or reserved segment, and a
        # base-relative check covers exactly the segments `rglob` can
        # discover without resolving every path up front.
        all_files = [p for p in base.rglob("*") if p.is_file() and not _check_deny_list(str(p.relative_to(base)))]
        if glob:
            return [p for p in all_files if p.match(glob)]
        return all_files
