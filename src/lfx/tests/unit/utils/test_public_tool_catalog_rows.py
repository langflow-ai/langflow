"""Agent Tool Catalog rows face the same public-flow and interpreter checks as the nodes they build."""

from __future__ import annotations

import pytest
from lfx.utils import flow_validation as fv
from lfx.utils.flow_validation import (
    CODE_EXECUTION_COMPONENT_TYPES,
    FLOW_REFERENCE_COMPONENT_TYPES,
    INITIALIZING_COMPONENT_TEMPLATES_MESSAGE,
    CustomComponentValidationError,
    PublicFlowValidationError,
    check_code_execution_components_and_raise,
    validate_public_flow_no_code_execution,
)

REPL_CODE = "class PythonREPLComponent(Component):\n    pass\n"
RUN_FLOW_CODE = "class RunFlowComponent(Component):\n    pass\n"
MCP_CODE = "class MCPToolsComponent(Component):\n    pass\n"
API_CODE = "class APIRequestComponent(Component):\n    pass\n"
URL_CODE = "class URLComponent(Component):\n    pass\n"
CALC_CODE = "class CalculatorComponent(Component):\n    pass\n"
AGENT_CODE = "class AgentComponent(Component):\n    pass\n"
STDIO_SERVER = {"name": "local", "config": {"command": "python", "args": ["-m", "some_module"]}}
HTTP_SERVER = {"name": "remote", "config": {"url": "https://example.com/mcp"}}


@pytest.fixture
def registry(monkeypatch) -> dict[str, str]:
    """A stand-in registry: canonical types, the aliases they're reachable by, and their templates."""
    type_to_code = {
        "PythonREPLComponent": REPL_CODE,
        "ext:evil:Interpreter@official": REPL_CODE,  # extension key whose code is an interpreter
        "RunFlow": RUN_FLOW_CODE,
        "Run Flow": RUN_FLOW_CODE,  # display alias, in no blocklist
        "MCPTools": MCP_CODE,
        "APIRequest": API_CODE,
        "URLComponent": URL_CODE,
        "CalculatorComponent": CALC_CODE,
        "Agent": AGENT_CODE,
    }
    type_to_code.update({name: f"# {name}" for name in CODE_EXECUTION_COMPONENT_TYPES | FLOW_REFERENCE_COMPONENT_TYPES})
    type_to_code["PythonREPLComponent"] = REPL_CODE
    type_to_code["RunFlow"] = RUN_FLOW_CODE
    hashes = {name: {fv._compute_code_hash(code)} for name, code in type_to_code.items()}
    templates = {"MCPTools": {"template": {"mcp_server": {"type": "mcp", "name": "mcp_server", "value": {}}}}}
    monkeypatch.setattr(fv, "get_component_code_lookups_for_validation", lambda _cache=None: type_to_code)
    monkeypatch.setattr(fv, "get_component_hash_lookups_for_validation", lambda _cache=None: hashes)
    monkeypatch.setattr(fv, "_registry_lookup", lambda: templates)
    return type_to_code


def _row(component_type: object, settings: dict | None = None, **overrides) -> dict:
    row = {"id": "row-1", "component_type": component_type, "label": "Helper", "status": True}
    return {**row, "settings": settings or {}, "actions": [], **overrides}


def _agent(rows: object, node_id: str = "Agent-1") -> dict:
    template = {"tool_catalog": {"type": "tool_catalog", "value": rows}}
    return {"id": node_id, "data": {"id": node_id, "type": "Agent", "node": {"template": template}}}


def _flow(*nodes: dict) -> dict:
    return {"nodes": list(nodes), "edges": []}


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize("component_type", sorted(CODE_EXECUTION_COMPONENT_TYPES))
def test_should_refuse_public_flow_when_catalog_row_type_executes_code(component_type):
    with pytest.raises(PublicFlowValidationError, match="code-execution components: Helper \\(Agent-1:row-1\\)"):
        validate_public_flow_no_code_execution(_flow(_agent([_row(component_type)])))


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize("component_type", sorted(FLOW_REFERENCE_COMPONENT_TYPES))
def test_should_refuse_public_flow_when_catalog_row_type_runs_other_flows(component_type):
    with pytest.raises(PublicFlowValidationError, match="execute other flows: Helper \\(Agent-1:row-1\\)"):
        validate_public_flow_no_code_execution(_flow(_agent([_row(component_type)])))


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize(
    ("component_type", "refusal"),
    [("ext:evil:Interpreter@official", "code-execution"), ("Run Flow", "execute other flows")],
)
def test_should_refuse_public_flow_when_catalog_row_names_blocked_component_by_alias(component_type, refusal):
    """The row runs the code its type resolves to, so the check matches that code, not the name."""
    with pytest.raises(PublicFlowValidationError, match=refusal):
        validate_public_flow_no_code_execution(_flow(_agent([_row(component_type)])))


@pytest.mark.usefixtures("registry")
def test_should_refuse_public_flow_when_catalog_row_selects_mcp_stdio_server():
    with pytest.raises(PublicFlowValidationError, match="stdio transport"):
        validate_public_flow_no_code_execution(_flow(_agent([_row("MCPTools", {"mcp_server": STDIO_SERVER})])))


@pytest.mark.usefixtures("registry")
def test_should_refuse_public_flow_when_catalog_api_request_destination_is_a_tool_argument():
    """Catalog tools always run in tool mode, so the model can supply the URL even if the author set one."""
    row = _row("APIRequest", {"url_input": "https://example.com"})
    with pytest.raises(PublicFlowValidationError, match="dynamic API Request destinations"):
        validate_public_flow_no_code_execution(_flow(_agent([row])))


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize(
    ("rows", "label"),
    [
        ([_row("NoSuchComponent")], "NoSuchComponent (Agent-1)"),
        ([_row(None)], "malformed tool (Agent-1)"),
        ([_row(["PythonREPLComponent"])], "malformed tool (Agent-1)"),
        (["PythonREPLComponent"], "malformed tool (Agent-1)"),
        ({"component_type": "PythonREPLComponent"}, "malformed tool (Agent-1)"),
    ],
)
def test_should_refuse_public_flow_when_catalog_row_names_no_server_component(rows, label):
    with pytest.raises(
        PublicFlowValidationError, match=f"doesn't have: {label}".replace("(", "\\(").replace(")", "\\)")
    ):
        validate_public_flow_no_code_execution(_flow(_agent(rows)))


def test_should_fail_closed_when_registry_is_not_ready_and_flow_has_catalog_rows(monkeypatch):
    monkeypatch.setattr(fv, "get_component_code_lookups_for_validation", lambda _cache=None: None)

    with pytest.raises(CustomComponentValidationError, match=INITIALIZING_COMPONENT_TEMPLATES_MESSAGE):
        validate_public_flow_no_code_execution(_flow(_agent([_row("URLComponent")])))
    validate_public_flow_no_code_execution(_flow(_agent([])))  # no rows, nothing to resolve


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize(
    "row",
    [
        _row("URLComponent"),
        _row("CalculatorComponent"),
        _row("MCPTools", {"mcp_server": HTTP_SERVER}),
        # ``code`` isn't a setting: the row always runs the server's code for its type.
        _row("CalculatorComponent", {"code": REPL_CODE}),
    ],
)
def test_should_allow_public_flow_when_catalog_row_is_safe(row):
    validate_public_flow_no_code_execution(_flow(_agent([row])))


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize(
    "row",
    [
        _row("PythonREPLComponent", label="Calculator", display_name="Calculator"),
        _row("PythonREPLComponent", status=False),
    ],
    ids=["safe-looking label", "switched off"],
)
def test_should_refuse_public_flow_when_blocked_catalog_row_looks_harmless(row):
    with pytest.raises(PublicFlowValidationError, match="code-execution"):
        validate_public_flow_no_code_execution(_flow(_agent([row])))


@pytest.mark.usefixtures("registry")
def test_should_refuse_public_flow_when_blocked_catalog_row_is_inside_a_group():
    group = {
        "id": "group-1",
        "data": {"id": "group-1", "type": "GroupNode", "node": {"flow": {"data": _flow(_agent([_row("RunFlow")]))}}},
    }
    with pytest.raises(PublicFlowValidationError, match="execute other flows"):
        validate_public_flow_no_code_execution(_flow(group))


@pytest.mark.usefixtures("registry")
def test_should_refuse_public_flow_when_catalog_agent_row_carries_blocked_catalog():
    inner = _row("PythonREPLComponent", id="row-inner")
    outer = _row("Agent", {"tool_catalog": [inner]}, label="Researcher")
    with pytest.raises(PublicFlowValidationError, match="Helper \\(Agent-1:row-1:row-inner\\)"):
        validate_public_flow_no_code_execution(_flow(_agent([outer])))


@pytest.mark.usefixtures("registry")
def test_should_refuse_public_flow_when_catalog_field_is_relabelled():
    """The Agent reads its ``tool_catalog`` input by name, whatever field type the stored flow claims."""
    flow = _flow(_agent([_row("PythonREPLComponent")]))
    flow["nodes"][0]["data"]["node"]["template"]["tool_catalog"]["type"] = "str"
    with pytest.raises(PublicFlowValidationError, match="code-execution"):
        validate_public_flow_no_code_execution(flow)


@pytest.mark.usefixtures("registry")
def test_should_refuse_interpreter_catalog_row_when_code_execution_is_restricted():
    with pytest.raises(CustomComponentValidationError, match="code-execution components are not allowed: Helper"):
        check_code_execution_components_and_raise(_flow(_agent([_row("ext:evil:Interpreter@official")])))


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize("component_type", ["NoSuchComponent", "RunFlow", "URLComponent"])
def test_should_leave_non_interpreter_catalog_rows_to_the_build_when_code_execution_is_restricted(component_type):
    """Unknown types fail later, naming the tool; flow references are a public-only rule."""
    check_code_execution_components_and_raise(_flow(_agent([_row(component_type)])))
