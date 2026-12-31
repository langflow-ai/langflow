"""Mask what people typed into names, ids, fields and evidence before the report shows it.

Each text is masked once per scan, so a name repeated across many findings costs one
pass, and only its first characters are read and shown, so a huge name cannot slow
the scan down.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.detectors import redact_sensitive_text

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.findings import Finding

# Read well past what is shown, so a key that starts near the cut is still recognized and masked whole.
_READ = 1_000
_SHOWN = 400
_LAST_WORD = re.compile(r"\S+$")


def serializable(text: str) -> str:
    """A lone surrogate in a name would break the JSON response."""
    return text.encode("utf-8", "replace").decode("utf-8")


class Masker:
    def __init__(self) -> None:
        self._texts: dict[str, str] = {}
        self._ids: dict[str, str] = {}

    def text(self, value: str) -> str:
        found = self._texts.get(value)
        if found is None:
            masked = serializable(redact_sensitive_text(value[:_READ]))
            cut = len(value) > _READ
            # A key the read limit cuts in half is not recognized, so the half that is left is dropped too.
            masked = _LAST_WORD.sub("", masked) if cut else masked
            found = masked if not cut and len(masked) <= _SHOWN else f"{masked[:_SHOWN]}…"
            self._texts[value] = found
        return found

    def ident(self, value: str) -> str:
        """An id is shown as it is, or hidden whole when masking would change it: it then holds a secret."""
        found = self._ids.get(value)
        if found is None:
            head = serializable(value[:_READ])
            hidden = redact_sensitive_text(head) != head or len(value) > _SHOWN
            found = "[hidden id]" if hidden else head
            self._ids[value] = found
        return found

    def ref(self, ref: dict[str, str]) -> dict[str, str]:
        return {"id": self.ident(ref["id"]), "name": self.text(ref["name"])}

    def finding(self, finding: Finding) -> dict[str, Any]:
        result = finding.to_dict()
        for key in ("evidence", "field"):
            if key in result:
                result[key] = self.text(result[key])
        if "components" in result:
            result["components"] = [self.ref(ref) for ref in result["components"]]
        return result
