"""The report: shape, order, caps, prompt excerpts and resilience to a broken rule."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan import scanner
from lfx.mcp.flow_scan.checklist import PROMPT_CHECKS
from lfx.mcp.flow_scan.findings import MAX_COMPONENTS, SEVERITIES, Finding
from lfx.mcp.flow_scan.scanner import MAX_FINDINGS, MAX_PROMPTS, PROMPT_EXCERPT_CHARS, scan_flow

from tests.unit.mcp.flow_scan.flows import (
    FLOW_ID,
    agent,
    field,
    flow,
    gmail_send,
    node,
    tool_edge,
    vector_store,
    web_search,
)

if TYPE_CHECKING:
    import pytest


def risky_flow() -> dict[str, Any]:
    owner, search, docs, mail = agent(max_iterations=400), web_search(), vector_store(), gmail_send()
    repl = node("PythonREPLComponent", class_name="PythonREPLComponent")
    return flow(
        [owner, search, docs, mail, repl],
        [tool_edge(search, owner), tool_edge(docs, owner), tool_edge(mail, owner), tool_edge(repl, owner)],
        access_type="PUBLIC",
    )


def test_the_report_has_a_stable_shape() -> None:
    report = scan_flow(risky_flow(), version="1.15.0", config={})

    assert set(report) == {
        "flow",
        "server",
        "summary",
        "findings",
        "prompts_to_review",
        "prompt_checks",
        "next_steps",
        "limits",
        "knowledge_as_of",
    }
    assert report["flow"] == {
        "id": FLOW_ID,
        "name": "Test flow",
        "components": 5,
        "connections": 4,
        "exposure": ["public link"],
    }
    assert report["server"] == {"version": "1.15.0"}
    assert set(report["summary"]) == {*SEVERITIES, "total"}
    assert report["summary"]["total"] == len(report["findings"])


def test_prompt_checks_come_only_with_prompts_to_review() -> None:
    with_prompt = scan_flow(flow([agent()]))
    without_prompt = scan_flow(flow([node("Dotenv", class_name="DotenvComponent")]))

    assert with_prompt["prompt_checks"] == list(PROMPT_CHECKS)
    assert "prompt_checks" not in without_prompt


def test_findings_are_sorted_by_severity() -> None:
    ranks = [SEVERITIES.index(finding["severity"]) for finding in scan_flow(risky_flow())["findings"]]

    assert ranks == sorted(ranks)
    assert ranks[0] == 0


def test_a_flow_only_its_owner_reaches_says_so() -> None:
    assert scan_flow(flow([agent()]))["flow"]["exposure"] == ["owner only"]


def test_next_steps_ask_before_changing_anything() -> None:
    steps = " ".join(scan_flow(flow([agent()]))["next_steps"])

    assert "Change nothing until the user says" in steps
    assert "save_flow_version" in steps


def test_findings_beyond_the_cap_are_counted_not_listed() -> None:
    nodes = [node("Dotenv", class_name="DotenvComponent") for _ in range(MAX_FINDINGS + 15)]

    report = scan_flow(flow(nodes), version="1.13.3")

    assert len(report["findings"]) == MAX_FINDINGS
    assert report["omitted_findings"] == 15
    assert report["summary"]["total"] == MAX_FINDINGS + 15


def test_a_finding_names_its_first_components_and_counts_the_rest() -> None:
    owner = agent()
    tools = [web_search() for _ in range(15)] + [vector_store() for _ in range(15)] + [gmail_send() for _ in range(15)]

    report = scan_flow(flow([owner, *tools], [tool_edge(tool, owner) for tool in tools]))

    [finding] = [f for f in report["findings"] if f["rule"] == "lethal-trifecta"]
    assert len(finding["components"]) == MAX_COMPONENTS
    assert finding["more_components"] == 46 - MAX_COMPONENTS
    assert finding["components"][0]["name"] == "Agent"


def test_prompts_are_excerpted_with_secrets_and_personal_data_masked() -> None:
    key = "sk-" + "proj-" + ("Ab3" * 12)
    long_prompt = f"Use {key} for billing. Escalate to joana.lima@empresa.com.br. " + "x" * 2000
    owner = agent(system_prompt=long_prompt)

    [entry] = scan_flow(flow([owner]))["prompts_to_review"]

    assert entry["field"] == "system_prompt"
    assert entry["chars"] == len(long_prompt)
    assert len(entry["excerpt"]) <= PROMPT_EXCERPT_CHARS
    assert key not in entry["excerpt"]
    assert "joana.lima" not in entry["excerpt"]


def test_a_token_that_crosses_the_excerpt_cut_is_still_redacted() -> None:
    jwt = "ey" + "J" + "a" * 300 + ".ey" + "J" + "b" * 400 + "." + "c" * 86
    owner = agent(system_prompt="x" * 200 + " " + jwt)

    [entry] = scan_flow(flow([owner]))["prompts_to_review"]

    assert "a" * 40 not in entry["excerpt"]


def test_prompt_templates_are_reviewed_and_the_list_is_capped() -> None:
    prompts = [
        node("Prompt", class_name="PromptComponent", template={"template": field(f"Prompt {index}")})
        for index in range(MAX_PROMPTS + 5)
    ]

    entries = scan_flow(flow(prompts))["prompts_to_review"]

    assert len(entries) == MAX_PROMPTS
    assert entries[0]["excerpt"] == "Prompt 0"


def test_a_broken_rule_is_reported_and_the_others_still_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_ctx: Any) -> list[Finding]:
        msg = "boom"
        raise KeyError(msg)

    monkeypatch.setattr(scanner, "RULES", (broken, *scanner.RULES))

    report = scan_flow(risky_flow())

    assert report["findings"]
    assert any("broken" in limit for limit in report["limits"])


def test_a_langflow_base_version_is_not_mistaken_for_an_old_langflow() -> None:
    report = scan_flow(flow([agent()]), version="0.12.3")

    assert [f for f in report["findings"] if f["rule"] == "outdated-langflow"] == []
    assert report["server"] == {"version": "unknown"}
    assert any("langflow-base" in limit for limit in report["limits"])


def test_names_typed_by_people_are_redacted_too() -> None:
    key = "sk-" + "proj-" + ("Ab3" * 12)
    owner = agent(system_prompt="Be brief.")
    owner["data"]["node"]["display_name"] = f"Agent {key}"
    repl = node(
        "PythonREPLComponent", class_name="PythonREPLComponent", name=f"REPL for ana.souza@empresa.com.br {key}"
    )

    report = scan_flow({**flow([owner, repl], [tool_edge(repl, owner)]), "name": "Flow of joana.lima@empresa.com.br"})

    text = str(report)
    assert key not in text
    assert "ana.souza" not in text
    assert "joana.lima" not in text


def test_the_limits_say_chat_output_images_can_leak() -> None:
    assert any("image" in limit for limit in scan_flow(flow([agent()]))["limits"])


def test_scanning_never_changes_the_flow() -> None:
    original = risky_flow()
    snapshot = repr(original)

    scan_flow(original, version="1.15.0", config={"allow_custom_components": True})

    assert repr(original) == snapshot


def test_an_address_that_crosses_the_excerpt_cut_is_masked_whole() -> None:
    owner = agent(system_prompt="x " * ((PROMPT_EXCERPT_CHARS - 10) // 2) + "maria.souza@gmail.com wrote in")

    [entry] = scan_flow(flow([owner]))["prompts_to_review"]

    assert "maria.souz" not in entry["excerpt"]
