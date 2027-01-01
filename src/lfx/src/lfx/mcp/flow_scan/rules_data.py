"""Rules about data sitting in the flow: keys, personal data and risky URLs."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.component_roles import FETCH, LLM
from lfx.mcp.flow_scan.credentials import is_credential_field
from lfx.mcp.flow_scan.detectors import (
    DUMMY_VALUES,
    MIN_SECRET,
    field_text,
    find_secrets,
    header_credentials,
    internal_host,
    is_sample_value,
    url_credentials,
    urls_in,
)
from lfx.mcp.flow_scan.findings import Finding
from lfx.mcp.flow_scan.personal_data import STRONG_PII, find_personal_data
from lfx.mcp.flow_scan.sinks import URL_FIELDS

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lfx.mcp.flow_scan.context import ScanContext
    from lfx.mcp.flow_scan.flow_graph import FlowNode

_SKIPPED_FIELDS = {"model", "output_schema"}
# Recipients and senders configure where a message goes; they do not put a person's data in front of a model.
_ADDRESS_FIELDS = {
    "to",
    "cc",
    "bcc",
    "recipient",
    "recipients",
    "recipient_email",
    "from",
    "from_email",
    "sender",
    "sender_email",
    "reply_to",
    "phone_number",
    "to_number",
    "from_number",
}
_BULK_PII = 10
_MIN_UNMASKED_SECRET = 12
_TEMPLATE_VARIABLE = re.compile(r"^\{\{?\s*[A-Za-z_][\w.]*\s*\}?\}$")


def _json_credential(value: str) -> bool:
    """A credential pasted as JSON, such as a service-account key or an OAuth client: look inside it."""
    if _TEMPLATE_VARIABLE.match(value):
        return False
    try:
        parsed = json.loads(value)
    except (ValueError, RecursionError):
        parsed = None
    return bool(find_secrets(value) or header_credentials(parsed))


def _reference(value: str) -> bool:
    """A variable name, a placeholder or a sample, not a key: ``OPENAI_API_KEY``, ``$KEY``, ``<key>``, ``changeme``."""
    if value.isupper() and " " not in value and not find_secrets(value):
        return True  # an AKIA... key is upper case too
    return len(value) < MIN_SECRET or value.lower() in DUMMY_VALUES or is_sample_value(value) or value[0] in "$<"


def _masked(spec: dict[str, Any]) -> bool:
    return bool(spec.get("password")) or spec.get("_input_type") == "SecretStrInput"


def _literal_credential(spec: dict[str, Any]) -> bool:
    """A credential field that holds the key itself, not the name of a global variable."""
    value = spec.get("value")
    if not isinstance(value, str) or not value.strip():
        return False
    value = value.strip()
    if spec.get("load_from_db"):
        return bool(find_secrets(value))  # a key pasted over a variable binding still travels with the flow
    if value.startswith("{"):
        return _json_credential(value)
    if _reference(value):
        return False
    if "://" in value:
        return url_credentials(value) != ""
    # Only the field name says it is a secret, so ask for something shaped like a key.
    return _masked(spec) or (len(value) >= _MIN_UNMASKED_SECRET and " " not in value)


def _literal_fields(node: FlowNode) -> tuple[list[str], list[str]]:
    """Credential fields holding a literal key: those Langflow masks, and those shown in plain text."""
    masked: list[str] = []
    plain: list[str] = []
    for name, spec in node.template.items():
        if isinstance(spec, dict) and is_credential_field(name, spec) and _literal_credential(spec):
            (masked if spec.get("password") else plain).append(name)
    return masked, plain


def text_fields(node: FlowNode) -> Iterator[tuple[str, dict[str, Any]]]:
    """The fields of a node whose text can hold a secret or personal data.

    Stock component code is skipped: it is Langflow's own source, the same in every
    flow. Code the person edited is scanned like any other text.
    """
    for name, spec in node.template.items():
        if not isinstance(spec, dict) or name.startswith("_") or name in _SKIPPED_FIELDS:
            continue
        if is_credential_field(name, spec) or (name == "code" and not node.edited):
            continue
        yield name, spec


def _texts(ctx: ScanContext) -> Iterator[tuple[dict[str, str], str, Any]]:
    """``(component, field, value)`` for every text field, canvas notes included."""
    for node in ctx.graph.nodes.values():
        for name, spec in text_fields(node):
            yield node.ref(), name, spec.get("value")
    for note_id, text in ctx.graph.notes:
        yield {"id": note_id, "name": "Note"}, "note", text


def hardcoded_secrets(ctx: ScanContext) -> list[Finding]:
    findings = []
    for node in ctx.graph.nodes.values():
        masked, plain = _literal_fields(node)
        if not masked and not plain:
            continue
        findings.append(
            Finding(
                rule="secret-stored-in-flow",
                severity="critical" if plain else "high",
                title="A key is typed into the flow instead of a global variable",
                components=[node.ref()],
                field_name=", ".join(masked + plain),
                evidence=(
                    f"{len(plain)} field(s) show the key in plain text and export it with the flow"
                    if plain
                    else f"{len(masked)} credential field(s) hold a literal value"
                ),
                risk=(
                    "The key travels with the flow: anyone who can open, duplicate or export it can get the key, "
                    "and 'Save with my API keys' writes it into the exported JSON."
                ),
                fix=(
                    "Create a Credential global variable (Settings > Global Variables) and select it in the field, "
                    "then rotate the exposed key at the provider."
                ),
                refs=("LLM02", "ASI03", "AML.T0055", "AML.T0083"),
            )
        )
    return findings


def secrets_in_text(ctx: ScanContext) -> list[Finding]:
    findings = []
    for ref, name, value in _texts(ctx):
        hits = find_secrets(field_text(value)) + header_credentials(value)
        if not hits:
            continue
        findings.append(
            Finding(
                rule="secret-in-text",
                severity="critical",
                title="A secret is written in a text field",
                components=[ref],
                field_name=name,
                evidence=f"{', '.join(sorted({hit.kind for hit in hits}))}: {hits[0].sample}",
                risk=(
                    "Text in a flow is exported with it, sent to the model provider when it is part of a prompt, "
                    "and kept in traces and logs. Treat the secret as leaked."
                ),
                fix=(
                    "Rotate the secret now, remove it from the text, and pass it through a Credential global "
                    "variable or the component's own credential field."
                ),
                refs=("LLM02", "LLM07", "ASI03", "AML.T0055"),
            )
        )
    return findings


def personal_data(ctx: ScanContext) -> list[Finding]:
    findings = []
    # A public flow's prompts, notes and texts are served to anyone with the link, whether or not it runs.
    public = ctx.link.reads
    for ref, name, value in _texts(ctx):
        hits = [] if name in _ADDRESS_FIELDS else find_personal_data(field_text(value))
        if not hits:
            continue
        counts: dict[str, int] = {}
        for hit in hits:
            counts[hit.kind] = counts.get(hit.kind, 0) + 1
        bulk = len(hits) >= _BULK_PII
        severity = "medium" if bulk or STRONG_PII & counts.keys() else "low"
        severity = {"low": "medium", "medium": "high"}[severity] if public else severity
        findings.append(
            Finding(
                rule="personal-data-in-flow",
                severity=severity,
                title="Personal data is written into the flow",
                components=[ref],
                field_name=name,
                evidence=f"{', '.join(f'{n} {kind}' for kind, n in sorted(counts.items()))} (e.g. {hits[0].sample})"
                + ("; anyone with the link can read the flow" if public else ""),
                risk=(
                    "Personal data typed into a flow is exported with it, and when it is part of a prompt it goes "
                    "to the model provider on every run and a user can coax the model into repeating it "
                    "(LGPD/GDPR exposure)."
                ),
                fix=(
                    "Remove personal data from prompts and defaults; fetch it at run time only for the person it "
                    "belongs to, and keep it out of traces."
                ),
                refs=("LLM02", "LLM07"),
            )
        )
    return findings


def _url_findings(node: FlowNode, name: str, url: str) -> Iterator[Finding]:
    credential = url_credentials(url)
    if credential:
        user_password = credential.startswith("user and password")
        yield Finding(
            rule="credential-in-url",
            severity="critical" if user_password else "high",
            title="A URL carries a credential",
            components=[node.ref()],
            field_name=name,
            evidence=credential,
            risk="The URL is exported with the flow and ends up in logs, traces and referrer headers.",
            fix="Move the password or token to a Credential global variable and rotate it.",
            refs=("LLM02", "ASI03", "AML.T0055", "CWE-598"),
        )
    if name not in URL_FIELDS or FETCH not in node.roles or LLM in node.roles:
        return
    host = internal_host(url)
    if host:
        yield Finding(
            rule="request-to-internal-host",
            severity="info",
            title="The flow calls an internal address",
            components=[node.ref()],
            field_name=name,
            evidence=host,
            risk=(
                "SSRF protection, on by default, blocks this request unless the host is allowed; check that the "
                "flow is meant to reach it."
            ),
            fix=(
                "Keep LANGFLOW_SSRF_PROTECTION_ENABLED on and add the host to LANGFLOW_SSRF_ALLOWED_HOSTS only if "
                "the flow is meant to reach it."
            ),
            refs=("LLM06", "ASI02", "CWE-918"),
        )


def risky_urls(ctx: ScanContext) -> list[Finding]:
    findings = []
    for node in ctx.graph.nodes.values():
        for name, spec in text_fields(node):
            for url in urls_in(field_text(spec.get("value"))):
                findings.extend(_url_findings(node, name, url))
    return findings


RULES = (hardcoded_secrets, secrets_in_text, personal_data, risky_urls)
