"""Renders artifact content for ``read_artifact``: line numbers, paging and outlines.

Every read is bounded twice, by lines and by bytes, because an artifact is up to
2 MB of one long line as easily as 50k short ones, and a tool result is spent
model context. A read too big to return whole comes back as an outline with line
numbers so the next call can ask for the range it wants.
"""

from __future__ import annotations

import re

READ_MAX_LINES = 400
READ_MAX_BYTES = 24 * 1024
_TRUNCATION_NOTE = "\n... truncated at 24 KB; read a smaller range."
_OUTLINE_LINE_MAX_CHARS = 160

# html/svg: elements the author named (an id or a class) plus headings — the
# landmarks a reader needs to ask for the right range.
_MARKUP_LANDMARK = re.compile(r"<\s*[a-zA-Z][\w:-]*\b[^>]*?\b(?:id|class)\s*=|<\s*h[1-6]\b", re.IGNORECASE)
_MARKDOWN_HEADING = re.compile(r"^ {0,3}#{1,6}\s+\S")
# code: a definition at column 0. Indentation is the cheapest "top-level" test
# that holds across Python, JS/TS, Go, Rust and Java alike.
_CODE_DEFINITION = re.compile(
    r"^(?:export\s+|default\s+|public\s+|private\s+|protected\s+|static\s+|async\s+|pub\s+)*"
    r"(?:def|class|function|const|let|var|fn|func|type|interface|struct|impl|enum|trait)\b"
)


def format_artifact_read(
    header: str,
    content: str,
    kind: str,
    *,
    start_line: int | None = None,
    line_count: int | None = None,
) -> str:
    """Render one read: the caller's header line plus the body, never over 24 KB.

    ``start_line`` is 1-based. Without it, a small artifact comes back whole and a
    large one as an outline; with it, the range is clamped to the line and byte
    caps. The caller has already refused a ``start_line`` past the end, so it can
    name the artifact in that message.
    """
    lines = content.splitlines()
    if start_line is None and _fits_whole(content, lines):
        body = _numbered(lines, 1)
    elif start_line is None:
        body = _outline(content, kind, len(lines))
    else:
        wanted = READ_MAX_LINES if line_count is None else max(1, min(line_count, READ_MAX_LINES))
        body = _numbered(lines[start_line - 1 : start_line - 1 + wanted], start_line)
    return _capped(f"{header}\n{body}")


def build_artifact_outline(content: str, kind: str) -> str:
    """The landmark lines of an artifact, with their line numbers.

    Mermaid is returned whole: a diagram has no sub-structure worth summarizing
    and is short enough that an outline would cost more than it saves.
    """
    lines = content.splitlines()
    if kind == "mermaid":
        return _numbered(lines, 1)
    matcher = {
        "html": _MARKUP_LANDMARK.search,
        "svg": _MARKUP_LANDMARK.search,
        "markdown": _MARKDOWN_HEADING.match,
        "code": _CODE_DEFINITION.match,
    }.get(kind, _MARKDOWN_HEADING.match)
    landmarks = [
        f"{number:>6}: {_clip(line.strip())}" for number, line in enumerate(lines, 1) if line.strip() and matcher(line)
    ]
    return "\n".join(landmarks) if landmarks else "(no headings or named elements found)"


def _fits_whole(content: str, lines: list[str]) -> bool:
    return len(lines) <= READ_MAX_LINES and len(content.encode("utf-8")) <= READ_MAX_BYTES


def _outline(content: str, kind: str, total_lines: int) -> str:
    return (
        f"Too large to return whole ({total_lines} lines). Outline below; read a range with "
        f"start_line and line_count (at most {READ_MAX_LINES} lines per call).\n"
        f"{build_artifact_outline(content, kind)}"
    )


def _numbered(lines: list[str], first_line: int) -> str:
    if not lines:
        return "(no lines in this range)"
    return "\n".join(f"{number:>6}: {line}" for number, line in enumerate(lines, first_line))


def _clip(line: str) -> str:
    return line if len(line) <= _OUTLINE_LINE_MAX_CHARS else f"{line[:_OUTLINE_LINE_MAX_CHARS]}..."


def _capped(text: str) -> str:
    """Hold a read to ``READ_MAX_BYTES`` including the note that says it was cut."""
    encoded = text.encode("utf-8")
    if len(encoded) <= READ_MAX_BYTES:
        return text
    budget = READ_MAX_BYTES - len(_TRUNCATION_NOTE.encode("utf-8"))
    return encoded[:budget].decode("utf-8", errors="ignore") + _TRUNCATION_NOTE
