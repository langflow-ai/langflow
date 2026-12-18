"""Run every security rule over one flow and shape the report an agent reads.

The scan is static: it reads the saved flow and, when given, the server's version
and public config, the project's MCP authentication, whether the flow is shared
publicly, and the flows it runs through Run Flow. It never runs a flow or calls a
model.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from lfx.log.logger import logger
from lfx.mcp.flow_scan import rules_components, rules_data, rules_exposure, rules_graph, rules_inputs
from lfx.mcp.flow_scan.called_flows import flow_capabilities
from lfx.mcp.flow_scan.checklist import KNOWLEDGE_AS_OF, PROMPT_CHECKS
from lfx.mcp.flow_scan.component_roles import LLM
from lfx.mcp.flow_scan.context import ScanContext, direct_link, langflow_version, refusals
from lfx.mcp.flow_scan.detectors import field_text, find_secrets, header_credentials, redact_sensitive_text
from lfx.mcp.flow_scan.findings import SEVERITIES, Finding, severity_rank
from lfx.mcp.flow_scan.flow_graph import FlowGraph
from lfx.mcp.flow_scan.masking import Masker, serializable
from lfx.mcp.flow_scan.report_limits import report_limits

if TYPE_CHECKING:
    from collections.abc import Callable

MAX_FINDINGS = 60
MAX_PROMPTS = 12
PROMPT_EXCERPT_CHARS = 400
_PROMPT_FIELDS = ("system_prompt", "system_message", "instructions", "template", "prompt")
_WITHHELD = "[withheld: this text holds a credential; remove it first, see the findings]"
# A2A treats a project that sets no authentication as open; MCP asks for the owner's key.
_A2A_OPEN = ("none", "unset")

RULES: tuple[Callable[[ScanContext], list[Finding]], ...] = (
    *rules_graph.RULES,
    *rules_inputs.RULES,
    *rules_components.RULES,
    *rules_data.RULES,
    *rules_exposure.RULES,
)

NEXT_STEPS = (
    "Tell the user the verdict first: the count of critical and high findings, then each finding in plain words "
    "(where, what can happen, the fix).",
    "Review each entry of prompts_to_review against prompt_checks: a static scan cannot judge what a prompt "
    "asks for. The langflow://security/checklist resource has the full checklist and fixes.",
    "Offer the fixes and wait. Change nothing until the user says which fixes to apply.",
    "Before the first change, call save_flow_version so the user can undo it with restore_flow_version.",
    "After the changes, run scan_flow_security again and show which findings are gone.",
)


def _excerpt(value: Any, text: str) -> str:
    """The whole text is masked before it is cut.

    A credential's shape can outlast masking (a PEM body, a header row), so a prompt that holds one is withheld.
    """
    if find_secrets(text) or header_credentials(value):
        return _WITHHELD
    return serializable(redact_sensitive_text(text))[:PROMPT_EXCERPT_CHARS]


def _prompts_to_review(graph: FlowGraph, masker: Masker) -> tuple[list[dict[str, Any]], int]:
    found = [
        (node, name, node.value(name, ""))
        for node in graph.nodes.values()
        if LLM in node.roles or "prompt" in node.key
        for name in _PROMPT_FIELDS
        if field_text(node.value(name, "")).strip()
    ]
    prompts = [
        {
            "component": masker.ref(node.ref()),
            "field": name,
            "chars": len(text),
            "excerpt": _excerpt(value, text),
        }
        for node, name, value in found[:MAX_PROMPTS]
        for text in [field_text(value)]
    ]
    return prompts, len(found)


def _run_rules(ctx: ScanContext) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    failed: list[str] = []
    for rule in RULES:
        try:
            findings.extend(rule(ctx))
        except Exception as exc:  # noqa: BLE001 - one broken rule must not hide what the others found
            name = getattr(rule, "__name__", repr(rule))
            logger.debug("Security rule %s failed: %r", name, exc)
            failed.append(name)
    findings.sort(key=lambda finding: (severity_rank(finding.severity), finding.rule))
    return findings, failed


def _context(
    flow: dict[str, Any],
    *,
    version: str | None,
    config: dict[str, Any],
    project_auth: str | None,
    public_share: str | None,
    share_in_force: bool,
    called: dict[str, Any],
    mcp_servers: dict[str, Any],
) -> ScanContext:
    code_allowed = config.get("allow_custom_components") is not False
    capabilities = {child: flow_capabilities(data, code_allowed=code_allowed) for child, data in called.items()}
    graph = FlowGraph(flow, called=capabilities, mcp_servers=mcp_servers)
    parsed = langflow_version(version)
    link = direct_link(published=graph.published, share=public_share, version=parsed, share_in_force=share_in_force)
    a2a_on = bool(config.get("a2a_enabled", not config))
    exposure = graph.exposure(
        public=link.runs,
        mcp_open=project_auth == "none",
        a2a_open=a2a_on and project_auth in _A2A_OPEN,
    )
    refused = refusals(graph, exposure, parsed)
    return ScanContext(graph=graph, exposure=exposure, version=parsed, config=config, link=link, refused=refused)


def scan_flow(
    flow: dict[str, Any],
    *,
    version: str | None = None,
    config: dict[str, Any] | None = None,
    project_auth: str | None = None,
    public_share: str | None = None,
    share_in_force: bool = False,
    called_flows: dict[str, Any] | None = None,
    mcp_servers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Scan a flow as returned by ``GET /api/v1/flows/{id}`` and return the report.

    ``project_auth`` is the project's MCP authentication type: ``none`` opens it to MCP and A2A callers,
    ``unset`` to A2A callers only. ``public_share`` is the widest permission level of the flow's public shares;
    ``share_in_force`` says one was created after the flow's last change, so no unpublishing has suppressed it.
    ``called_flows`` maps the ids of flows run through Run Flow to their JSON, and ``mcp_servers`` the names of MCP
    servers to their saved settings, or to ``None`` when those could not be read.
    """
    called = called_flows or {}
    ctx = _context(
        flow,
        version=version,
        config=config or {},
        project_auth=project_auth,
        public_share=public_share,
        share_in_force=share_in_force,
        called=called,
        mcp_servers={name: config for name, config in (mcp_servers or {}).items() if config},
    )
    findings, failed = _run_rules(ctx)
    masker = Masker()
    report = _report(ctx, findings, masker)
    report["limits"] = report_limits(
        ctx,
        masker,
        version=version,
        config=config,
        project_auth=project_auth,
        called=called,
        failed=failed,
        unread_servers=[name for name, config in (mcp_servers or {}).items() if config is None],
    )
    return report


def _report(ctx: ScanContext, findings: list[Finding], masker: Masker) -> dict[str, Any]:
    graph = ctx.graph
    counts = Counter(finding.severity for finding in findings)
    prompts, prompt_count = _prompts_to_review(graph, masker)
    report: dict[str, Any] = {
        "flow": {
            "id": masker.ident(graph.flow_id),
            "name": masker.text(graph.flow_name),
            "components": len({node.ref()["id"] for node in graph.nodes.values()}),
            "connections": len(graph.edges),
            "exposure": ctx.exposure or ["owner only"],
        },
        "server": {"version": str(ctx.version) if ctx.version else "unknown"},
        "summary": {**{severity: counts.get(severity, 0) for severity in SEVERITIES}, "total": len(findings)},
        "findings": [masker.finding(finding) for finding in findings[:MAX_FINDINGS]],
        "prompts_to_review": prompts,
        "next_steps": list(NEXT_STEPS),
        "limits": [],
        "knowledge_as_of": KNOWLEDGE_AS_OF,
    }
    report.update(_extras(prompts, prompt_count, len(findings)))
    return report


def _extras(prompts: list[dict[str, Any]], prompt_count: int, finding_count: int) -> dict[str, Any]:
    """Keys the report carries only when they say something: the checks for prompts, and what was left out."""
    extras: dict[str, Any] = {"prompt_checks": list(PROMPT_CHECKS)} if prompts else {}
    if prompt_count > MAX_PROMPTS:
        extras["omitted_prompts"] = prompt_count - MAX_PROMPTS
    if finding_count > MAX_FINDINGS:
        extras["omitted_findings"] = finding_count - MAX_FINDINGS
    return extras
