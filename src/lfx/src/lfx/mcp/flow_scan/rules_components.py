"""Rules about components that run code, touch files or reach other agents and servers."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.component_roles import AGENT, CALLER_INPUT, CODE_KEYS, LLM, MCP, SQL, TRIGGER
from lfx.mcp.flow_scan.detectors import internal_host
from lfx.mcp.flow_scan.findings import Finding, name_list
from lfx.mcp.flow_scan.legs import (
    SMART_TRANSFORM,
    SMART_TRANSFORM_FIX,
    open_to_outsiders,
    outside_reach,
    outsiders_reach,
    owner_only,
    smart_transform_old_code,
)

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.context import ScanContext
    from lfx.mcp.flow_scan.flow_graph import FlowNode

_DOTENV_RETIRED = "1.13.4"
_SANDBOXED = {"pythonrepl", "pythonrepltool", "pythoninterpreter"}
_PACKAGE_RUNNERS = {"npx", "uvx", "pipx", "bunx", "pnpx"}
_SHELLS = {"bash", "sh", "zsh", "dash", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh"}
_SHELL_FLAGS = {"-c", "/c", "-command", "-encodedcommand"}
_HOST_ACCESS = re.compile(r"^--privileged$|^--(?:pid|network|ipc)=host$|(?:^|=)/:")
_PINNED = re.compile(r"(?:@|==)v?\d")
_FILE_NAME_FIELDS = {"file_name", "file_path", "path", "filename"}


def _runs_code(node: FlowNode) -> bool:
    """On Langflow's own code-execution list; CSV agent and Smart Transform get rules of their own."""
    return bool(node.keys & CODE_KEYS) and not ("csvagent" in node.keys or SMART_TRANSFORM & node.keys)


def _code_severity(ctx: ScanContext, node: FlowNode) -> tuple[str, str]:
    if "policies" in node.keys:
        return "low", "it runs code generated from the policy text you wrote"
    driven_by_agent = ctx.graph.used_as_tool(node.id)
    if not driven_by_agent and not ctx.graph.inbound(node.id):
        return "low", "it runs only the code written into the flow, with no input"
    how = "an agent decides what code to run" if driven_by_agent else "other components feed it input"
    outsiders = outside_reach(ctx, node)
    if outsiders:
        return "critical", f"{how}, and {name_list(source.name for source in outsiders)} reach it from outside"
    return "high", how


def code_runs_on_server(ctx: ScanContext) -> list[Finding]:
    findings = []
    for node in ctx.graph.nodes.values() if ctx.code_allowed else ():
        if not _runs_code(node):
            continue
        severity, how = _code_severity(ctx, node)
        sandbox = (
            "run it in the microVM sandbox (LANGFLOW_SANDBOX_BACKEND), "
            if _SANDBOXED & node.keys
            else "keep its inputs fixed, "
        )
        findings.append(
            Finding(
                rule="code-runs-on-server",
                severity=severity,
                title="The flow runs Python code on the Langflow server",
                components=[node.ref()],
                evidence=how,
                risk=(
                    "Code here runs with the server's rights. A prompt injection, or anyone who can feed this "
                    "component input, can read keys and files or reach the internal network."
                ),
                fix=(
                    f"Remove the component if the flow can do without it. Otherwise {sandbox}never feed it "
                    "untrusted input, and require approval when an agent calls it. "
                    "LANGFLOW_BLOCK_CODE_INTERPRETER_COMPONENTS=true blocks these components server-wide."
                ),
                refs=("LLM05", "LLM06", "ASI05", "AML.T0050", "AML.T0105"),
            )
        )
    return findings


def _custom_code_severity(ctx: ScanContext, node: FlowNode) -> str:
    """Runs without a key swap in the server's own code from 1.12.0, so only a webhook or a trigger feeds edits."""
    outsiders = [
        source
        for source in outsiders_reach(ctx, node.id, gated=True)
        if TRIGGER in source.roles or (CALLER_INPUT in source.roles and not ctx.visitor_code_swapped)
    ]
    return "medium" if outsiders else "low"


def custom_code(ctx: ScanContext) -> list[Finding]:
    return [
        Finding(
            rule="custom-component-code",
            severity=_custom_code_severity(ctx, node),
            title="A component runs code written or edited for this flow",
            components=[node.ref()],
            evidence="the component's code differs from the built-in one",
            risk=(
                "Custom code runs with the server's rights and gets none of the review built-in components get. "
                "Copied community code can hide a backdoor."
            ),
            fix=(
                "Review the code line by line, prefer a built-in component, and keep custom code admin-only "
                "(LANGFLOW_CUSTOM_COMPONENT_ADMIN_ONLY=true, the default since 1.13.3)."
            ),
            refs=("LLM03", "ASI04", "ASI05", "AML.T0050"),
        )
        for node in ctx.graph.nodes.values()
        if ctx.code_allowed and (node.edited or "custom" in node.keys) and not _runs_code(node)
    ]


def _smart_transform_finding(ctx: ScanContext, node: FlowNode) -> Finding:
    old_code = smart_transform_old_code(node)
    outdated = True if old_code else ctx.version_below(SMART_TRANSFORM_FIX)
    severity = {True: "critical", False: "medium", None: "high"}[outdated]
    evidence = (
        "the saved component code runs the generated filter with full Python builtins"
        if old_code
        else "server older than 1.10.3 (CVE-2026-7700)"
        if outdated
        else "the filter is generated by the model at run time"
    )
    return Finding(
        rule="model-writes-code",
        severity=severity,
        title="Smart Transform turns model output into code",
        components=[node.ref()],
        evidence=evidence,
        risk=(
            "Data fed to Smart Transform can carry instructions that change the generated filter; with the old "
            "component code or before 1.10.3 that reached code execution (CVE-2026-7700)."
        ),
        fix="Upgrade to 1.10.3 or later, update the component to its current code, and feed it only data you trust.",
        refs=("LLM01", "LLM05", "ASI05", "AML.T0051", "AML.T0050"),
    )


def _csv_agent_finding(ctx: ScanContext, node: FlowNode) -> Finding:
    return Finding(
        rule="model-writes-code",
        severity="critical" if outside_reach(ctx, node) else "high",
        title="The model writes code that this component runs",
        components=[node.ref()],
        evidence="allow_dangerous_code is on",
        risk=(
            "Whatever steers the model (a user message, a cell in an uploaded file) steers the code. "
            "CVE-2026-27966 was this path in the CSV Agent."
        ),
        fix=(
            "Turn off allow_dangerous_code, or replace the agent with a structured query component; "
            "never feed it files or text from untrusted users."
        ),
        refs=("LLM01", "LLM05", "ASI05", "AML.T0050", "AML.T0102"),
    )


def _open_api_finding(ctx: ScanContext, node: FlowNode) -> Finding:
    return Finding(
        rule="agent-sends-any-request",
        severity="critical" if outside_reach(ctx, node) else "high",
        title="The agent can send any HTTP request",
        components=[node.ref()],
        evidence="allow_dangerous_requests is on",
        risk=(
            "The model may GET, POST, PUT or DELETE to any URL, so whatever steers it can change data "
            "or send what it read anywhere."
        ),
        fix="Turn off allow_dangerous_requests and give the agent only the API operations it needs.",
        refs=("LLM06", "ASI02", "AML.T0053", "CWE-918"),
    )


def agents_that_run_generated_code(ctx: ScanContext) -> list[Finding]:
    findings = []
    for node in ctx.graph.nodes.values():
        code_runs = ctx.code_allowed
        if code_runs and "csvagent" in node.keys and node.value("allow_dangerous_code", default=False) is True:
            findings.append(_csv_agent_finding(ctx, node))
        if code_runs and SMART_TRANSFORM & node.keys:
            findings.append(_smart_transform_finding(ctx, node))
        if "openapiagent" in node.keys and node.value("allow_dangerous_requests", default=False) is True:
            findings.append(_open_api_finding(ctx, node))
    return findings


def agents_that_write_sql(ctx: ScanContext) -> list[Finding]:
    findings = []
    for node in ctx.graph.nodes.values():
        model_driven = AGENT in node.roles or LLM in node.roles or ctx.graph.used_as_tool(node.id)
        if SQL not in node.roles or not model_driven:
            continue
        findings.append(
            Finding(
                rule="model-writes-sql",
                severity="high" if open_to_outsiders(ctx, node) else "medium",
                title="A model writes SQL that runs against a database",
                components=[node.ref()],
                evidence="model-generated queries run with the connection's rights",
                risk="A crafted question can make the model read other customers' rows, or change and delete data.",
                fix=(
                    "Connect with a read-only database user limited to the tables the flow needs, add row filters "
                    "for the person asking, and require approval if the agent's queries can write."
                ),
                refs=("LLM05", "LLM06", "ASI02", "AML.T0053", "CWE-89"),
            )
        )
    return findings


def _loads_dotenv(ctx: ScanContext, node: FlowNode) -> bool:
    """Dotenv only raises an error from 1.13.4 on, but a flow saved earlier still runs its old code."""
    if node.key != "dotenv":
        return False
    code = str(node.value("code", "") or "")
    return ctx.version_below(_DOTENV_RETIRED) is True or (ctx.saved_code_runs and "load_dotenv" in code)


def secrets_loaded_into_environment(ctx: ScanContext) -> list[Finding]:
    return [
        Finding(
            rule="secrets-loaded-into-process",
            severity="high",
            title="Dotenv loads a file of secrets into the server process",
            components=[node.ref()],
            risk="Every component and every flow on the server can then read those variables.",
            fix="Store each value as a Credential global variable and remove the Dotenv component.",
            refs=("LLM02", "ASI03", "AML.T0055"),
        )
        for node in ctx.graph.nodes.values()
        if _loads_dotenv(ctx, node)
    ]


def _file_system_finding(ctx: ScanContext, node: FlowNode) -> Finding:
    writable = node.value("read_only", default=False) is not True
    exposed = open_to_outsiders(ctx, node)
    severity = ("high" if writable else "medium") if exposed else ("medium" if writable else "low")
    return Finding(
        rule="agent-file-system-access",
        severity=severity,
        title="An agent can work with files on the server",
        components=[node.ref()],
        evidence="can write and delete files in its workspace" if writable else "reads files in its workspace",
        risk=(
            "A prompt injection can make the agent overwrite or delete files, or read files other flows "
            "left in the same workspace (shared by all users when auto-login is on)."
        ),
        fix="Turn on Read Only unless the flow must write, and set Workspace Sub-path to one folder.",
        refs=("LLM06", "ASI02", "AML.T0101"),
    )


def _named_from_outside(ctx: ScanContext, node: FlowNode) -> bool:
    """Text a caller or an outside event sends reaches the file name, with no person in between."""
    blocked = owner_only(ctx, node)
    return any(
        not (blocked and CALLER_INPUT in source.roles)
        for edge in ctx.graph.inbound(node.id)
        if edge.field_name in _FILE_NAME_FIELDS
        for source in outsiders_reach(ctx, edge.source, gated=True)
    )


def file_access(ctx: ScanContext) -> list[Finding]:
    findings = []
    for node in ctx.graph.nodes.values():
        if node.key == "filesystemtool" and ctx.graph.used_as_tool(node.id):
            findings.append(_file_system_finding(ctx, node))
        if node.key == "savetofile" and _named_from_outside(ctx, node):
            findings.append(
                Finding(
                    rule="writes-files-from-outside-input",
                    severity="low",
                    title="Outside input names the files the flow saves",
                    components=[node.ref()],
                    risk="Callers choose where files land and can fill the disk or bucket.",
                    fix="Fix the file name and folder in the component, and cap the size of what is saved.",
                    refs=("LLM10", "CWE-73"),
                )
            )
    return findings


def _server_config(node: FlowNode) -> dict[str, Any]:
    server = node.value("mcp_server")
    nested = server.get("config") if isinstance(server, dict) else None
    return nested if isinstance(nested, dict) else {}


def _launch(config: dict[str, Any]) -> tuple[str, list[str]]:
    """The program a stdio server starts with, without its folder, and its text arguments."""
    command = str(config.get("command") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    raw_args = config.get("args")
    return command, [arg for arg in raw_args if isinstance(arg, str)] if isinstance(raw_args, list) else []


def _unpinned(command: str, args: list[str]) -> str:
    packages = [arg for arg in args if not arg.startswith("-")]
    if command not in _PACKAGE_RUNNERS or not packages or any(_PINNED.search(arg) for arg in packages):
        return ""
    return packages[0]


def _command_risk(config: dict[str, Any]) -> tuple[str, str] | None:
    """A stdio server started through a shell or with host access, or fetched unpinned at each start."""
    command, args = _launch(config)
    if command in _SHELLS and any(arg.lower() in _SHELL_FLAGS for arg in args):
        return "high", f"{command} runs a shell command line at each start"
    if command in {"docker", "podman"} and any(_HOST_ACCESS.search(arg) for arg in args):
        return "high", f"{command} starts the server with access to the host"
    package = _unpinned(command, args)
    return ("medium", f"{command} downloads {package} at each start, with no pinned version") if package else None


def _mcp_server_risk(node: FlowNode) -> tuple[str, str]:
    """How the MCP server reaches the flow: TLS off, plain HTTP, a shell, host access, or unpinned code."""
    config = _server_config(node)
    if node.value("verify_ssl", default=True) is False or config.get("verify_ssl") is False:
        return "high", "TLS verification is off"
    url = str(config.get("url") or "")
    if url.startswith("http://") and not internal_host(url):
        return "medium", "the server is reached over plain HTTP"
    return _command_risk(config) or ("low", "tool names, descriptions and results are untrusted")


def remote_tools_and_agents(ctx: ScanContext) -> list[Finding]:
    findings = []
    for node in ctx.graph.nodes.values():
        if MCP in node.roles:
            severity, evidence = _mcp_server_risk(node)
            findings.append(
                Finding(
                    rule="mcp-server-tools",
                    severity=severity,
                    title="Tools come from an MCP server",
                    components=[node.ref()],
                    evidence=evidence,
                    risk=(
                        "An MCP server decides what its tools say and return; a compromised or updated server can "
                        "slip instructions into them (tool poisoning, rug pull)."
                    ),
                    fix=(
                        "Use only servers you control, pin the package version, start the server directly rather "
                        "than through a shell, keep verify_ssl on, turn off tools the flow does not need, and "
                        "require approval on tools that change data."
                    ),
                    refs=("LLM03", "LLM06", "ASI02", "ASI04", "AML.T0110", "AML.T0109"),
                )
            )
        if node.key == "a2aagent":
            findings.append(
                Finding(
                    rule="remote-agent",
                    severity="medium",
                    title="The flow talks to a remote agent",
                    components=[node.ref()],
                    risk="Its answers are untrusted input, and what the flow sends it leaves Langflow.",
                    fix="Send only the data the remote agent needs and treat its replies like any external content.",
                    refs=("ASI07", "LLM01", "AML.T0051"),
                )
            )
    return findings


RULES = (
    code_runs_on_server,
    custom_code,
    agents_that_run_generated_code,
    agents_that_write_sql,
    secrets_loaded_into_environment,
    file_access,
    remote_tools_and_agents,
)
