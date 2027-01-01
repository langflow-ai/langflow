"""The shape of one security finding the flow scan reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.reach import REACH_CAP

if TYPE_CHECKING:
    from collections.abc import Iterable

SEVERITIES = ("critical", "high", "medium", "low", "info")
# The report goes into an agent's context: name the first components, count the rest.
MAX_COMPONENTS = 20
_RANK = {name: index for index, name in enumerate(SEVERITIES)}


_NAMES_SHOWN = 6


def name_list(names: Iterable[str]) -> str:
    """``A, B, C and 4 more``: the components a finding names, sorted and capped for the report.

    The scan stops collecting what reaches one component at ``REACH_CAP``, so a count that big reads "at least".
    """
    unique = sorted(set(names))
    if len(unique) > _NAMES_SHOWN:
        at_least = "at least " if len(unique) >= REACH_CAP else ""
        return f"{', '.join(unique[:_NAMES_SHOWN])} and {at_least}{len(unique) - _NAMES_SHOWN} more"
    return ", ".join(unique) or "-"


def severity_rank(severity: str) -> int:
    return _RANK.get(severity, len(SEVERITIES))


@dataclass
class Finding:
    """One problem in a flow, with where it is, why it matters and how to fix it.

    ``refs`` holds OWASP Top 10 for LLM Applications 2025 (LLMxx), OWASP Top 10
    for Agentic Applications 2026 (ASIxx), MITRE ATLAS (AML.Txxxx) and CWE IDs.
    """

    rule: str
    severity: str
    title: str
    risk: str
    fix: str
    refs: tuple[str, ...]
    components: list[dict[str, str]] = field(default_factory=list)
    field_name: str = ""
    evidence: str = ""

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "rule": self.rule,
            "severity": self.severity,
            "title": self.title,
        }
        if self.components:
            result["components"] = self.components[:MAX_COMPONENTS]
            if len(self.components) > MAX_COMPONENTS:
                result["more_components"] = len(self.components) - MAX_COMPONENTS
        if self.field_name:
            result["field"] = self.field_name
        if self.evidence:
            result["evidence"] = self.evidence
        result["risk"] = self.risk
        result["fix"] = self.fix
        result["refs"] = list(self.refs)
        return result
