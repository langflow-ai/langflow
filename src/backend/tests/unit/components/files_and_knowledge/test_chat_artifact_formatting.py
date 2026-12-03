"""Paged reads and outlines: the two caps, and what each kind's outline keeps."""

import pytest
from lfx.components.files_and_knowledge._chat_artifact_formatting import (
    READ_MAX_BYTES,
    READ_MAX_LINES,
    build_artifact_outline,
    format_artifact_read,
)

HEADER = "'release-notes' v1 (markdown, 3 lines)"


def test_should_return_a_small_artifact_whole_with_line_numbers():
    read = format_artifact_read(HEADER, "alpha\nbeta", "markdown")

    assert read.splitlines() == [HEADER, "     1: alpha", "     2: beta"]


def test_should_return_an_outline_when_the_artifact_is_too_long_to_return_whole():
    content = "\n".join(["# Title", *["body"] * READ_MAX_LINES, "## Later"])

    read = format_artifact_read(HEADER, content, "markdown")

    assert "Outline below" in read
    assert "     1: # Title" in read
    assert f"{READ_MAX_LINES + 2:>6}: ## Later" in read
    assert "body" not in read


def test_should_return_an_outline_when_the_artifact_is_too_many_bytes_to_return_whole():
    """A handful of enormous lines is as unreturnable as thousands of small ones."""
    content = "# Title\n" + "x" * (READ_MAX_BYTES + 1)

    read = format_artifact_read(HEADER, content, "markdown")

    assert "Outline below" in read
    assert "xxx" not in read


@pytest.mark.parametrize(
    ("kind", "content", "kept", "dropped"),
    [
        ("markdown", "# Title\nprose\n## Section", ["# Title", "## Section"], ["prose"]),
        (
            "html",
            '<div id="chart"></div>\n<p>text</p>\n<h2>Heading</h2>\n<span class="note"></span>',
            ['<div id="chart">', "<h2>Heading</h2>", '<span class="note">'],
            ["<p>text</p>"],
        ),
        ("svg", '<g class="bars"></g>\n<rect x="1"/>', ['<g class="bars">'], ["<rect"]),
        (
            "code",
            "import os\n\n\ndef top():\n    def nested():\n        pass\n\n\nclass Thing:\n    pass",
            ["def top():", "class Thing:"],
            ["def nested", "import os"],
        ),
    ],
)
def test_should_keep_each_kinds_landmarks_in_its_outline(kind, content, kept, dropped):
    outline = build_artifact_outline(content, kind)

    for landmark in kept:
        assert landmark in outline
    for noise in dropped:
        assert noise not in outline


def test_should_return_a_mermaid_diagram_whole_rather_than_outlining_it():
    outline = build_artifact_outline("graph TD\n  A-->B", "mermaid")

    assert outline.splitlines() == ["     1: graph TD", "     2:   A-->B"]


def test_should_say_so_when_an_outline_finds_no_landmarks():
    assert "no headings" in build_artifact_outline("just prose\nmore prose", "markdown")


def test_should_number_a_range_from_the_requested_line():
    content = "\n".join(f"line {number}" for number in range(1, 11))

    read = format_artifact_read(HEADER, content, "code", start_line=4, line_count=2)

    assert read.splitlines() == [HEADER, "     4: line 4", "     5: line 5"]


def test_should_clamp_a_range_to_the_line_cap():
    content = "\n".join(["x"] * (READ_MAX_LINES * 3))

    read = format_artifact_read(HEADER, content, "code", start_line=1, line_count=READ_MAX_LINES * 2)

    assert len(read.splitlines()) == READ_MAX_LINES + 1


def test_should_never_return_more_than_the_byte_cap():
    content = "\n".join(["y" * 500] * READ_MAX_LINES)

    read = format_artifact_read(HEADER, content, "code", start_line=1)

    assert len(read.encode("utf-8")) <= READ_MAX_BYTES
    assert read.endswith("read a smaller range.")


def test_should_say_the_range_is_empty_rather_than_returning_nothing():
    """A range inside the file but past its last line still answers in words."""
    read = format_artifact_read(HEADER, "only one line", "code", start_line=1, line_count=1)

    assert "     1: only one line" in read
