"""Hide text that looks like a key before a tool result goes to the voice provider."""

from __future__ import annotations

import re

from lfx.mcp.flow_scan.detectors import hide_known_keys

HIDDEN = "[hidden]"
_MIN_RUN = 32
_MIN_MIXED_PART = 16
_SHORT_KEY = re.compile(r"(?<![A-Za-z0-9_-])(?:sk|pk)[-_][A-Za-z0-9_-]{8,}")
_LONG_RUN = re.compile(rf"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{{{_MIN_RUN},}}")
# Results are JSON, where the letter of an escape such as \n would hide the start of a key.
_JSON_ESCAPE = re.compile(r"(\\[bfnrt])")


def _hide_random_run(match: re.Match[str]) -> str:
    """A key has a long part that mixes letters and digits; UUIDs, component IDs and field names do not."""
    run = match.group(0)
    for part in re.split("[-_]", run):
        if len(part) >= _MIN_MIXED_PART and not part.isalpha() and not part.isdigit():
            return HIDDEN
    return run


def _hide_keys(text: str) -> str:
    text = _SHORT_KEY.sub(HIDDEN, hide_known_keys(text, HIDDEN))
    return _LONG_RUN.sub(_hide_random_run, text)


def redact(text: str) -> str:
    # The whole text first, because a private key spans lines.
    return "".join(map(_hide_keys, _JSON_ESCAPE.split(hide_known_keys(text, HIDDEN))))
