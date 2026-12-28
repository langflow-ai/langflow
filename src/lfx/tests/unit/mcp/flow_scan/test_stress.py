"""Stress: big flows, hostile text and concurrent scans finish fast and stay correct.

The time limits are generous on purpose: they catch a quadratic regex or graph walk
(minutes), not a slow CI runner (seconds).
"""

from __future__ import annotations

import asyncio
import itertools
import random
import time
from typing import Any

import pytest
from lfx.mcp.flow_scan.detectors import MAX_SCAN_CHARS
from lfx.mcp.flow_scan.scanner import MAX_FINDINGS, scan_flow
from lfx.mcp.server import client_scope

from tests.unit.mcp.fake_langflow import FakeLangflow
from tests.unit.mcp.flow_scan.flows import (
    agent,
    edge,
    field,
    flow,
    gmail_send,
    node,
    tool_edge,
    vector_store,
    web_search,
)

BIG_FLOW_SECONDS = 20.0
HOSTILE_FIELD_SECONDS = 3.0
HOSTILE_SIZE = 1_000_000


def timed_scan(flow_json: dict[str, Any], **scan: Any) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    report = scan_flow(flow_json, **scan)
    return report, time.perf_counter() - started


def test_a_chain_of_2000_agents_is_scanned_and_its_split_trifecta_found() -> None:
    agents = [agent() for _ in range(2000)]
    search, docs, mail = web_search(), vector_store(), gmail_send()
    edges = [edge(first, second, "input_value") for first, second in itertools.pairwise(agents)]
    edges += [tool_edge(search, agents[0]), tool_edge(docs, agents[0]), tool_edge(mail, agents[-1])]

    report, seconds = timed_scan(flow([*agents, search, docs, mail], edges))

    assert seconds < BIG_FLOW_SECONDS
    assert [f for f in report["findings"] if f["rule"] == "lethal-trifecta"]


def test_a_dense_random_graph_is_scanned_and_its_report_capped() -> None:
    rng = random.Random(7)  # noqa: S311 - a fixed seed reproduces the same graph
    makers = [
        agent,
        web_search,
        vector_store,
        gmail_send,
        lambda: node("PythonREPLComponent", class_name="PythonREPLComponent"),
        lambda: node("URLComponent", class_name="URLComponent"),
    ]
    nodes = [rng.choice(makers)() for _ in range(2000)]
    edges = []
    for _ in range(6000):
        first, second = sorted(rng.sample(range(len(nodes)), 2))
        fields = ["input_value", "tools", "system_prompt", "python_code", "ingest_data"]
        edges.append(edge(nodes[first], nodes[second], rng.choice(fields)))

    report, seconds = timed_scan(flow(nodes, edges, webhook=True))

    assert seconds < BIG_FLOW_SECONDS
    assert len(report["findings"]) == MAX_FINDINGS
    assert report["omitted_findings"] == report["summary"]["total"] - MAX_FINDINGS


def test_cycles_everywhere_terminate() -> None:
    nodes = [agent() for _ in range(300)]
    edges = [edge(a, b, "input_value") for a in nodes[:30] for b in nodes[:30] if a is not b]
    edges += [tool_edge(a, b) for a in nodes[30:60] for b in nodes[30:60] if a is not b]

    _, seconds = timed_scan(flow(nodes, edges, mcp_enabled=True))

    assert seconds < BIG_FLOW_SECONDS


HOSTILE_TEXT = {
    "token runs": "-eyJ" * (HOSTILE_SIZE // 4),
    "key prefix runs": "sk-" * (HOSTILE_SIZE // 3),
    "at signs": "a@" * (HOSTILE_SIZE // 2),
    "spaced digits": "1 " * (HOSTILE_SIZE // 2),
    "digits": "1" * HOSTILE_SIZE,
    "dotted digits": "1." * (HOSTILE_SIZE // 2),
    "padded keywords": ("pass" + "word" + " " * 50) * (HOSTILE_SIZE // 58),
    "url schemes": "http://" * (HOSTILE_SIZE // 7),
    "email dots": ("a." * 30 + "@b.") * (HOSTILE_SIZE // 64),
    "phone stubs": "(11) 9" * (HOSTILE_SIZE // 6),
    "aws prefixes": "AKIA" * (HOSTILE_SIZE // 4),
    "bearer runs": ("bear" + "er ") * (HOSTILE_SIZE // 7),
}


@pytest.mark.parametrize("text", list(HOSTILE_TEXT.values()), ids=list(HOSTILE_TEXT))
def test_hostile_text_in_a_prompt_is_scanned_in_linear_time(text: str) -> None:
    owner = agent(system_prompt=text)

    report, seconds = timed_scan(flow([owner]))

    assert seconds < HOSTILE_FIELD_SECONDS
    assert len(report["prompts_to_review"][0]["excerpt"]) <= 400


def test_text_past_the_scan_limit_is_not_read() -> None:
    key = "sk-" + "proj-" + ("Ab3" * 12)
    owner = agent(system_prompt="x" * MAX_SCAN_CHARS + " " + key)

    report = scan_flow(flow([owner]))

    assert [f for f in report["findings"] if f["rule"] == "secret-in-text"] == []


def test_many_large_fields_and_deep_nesting_are_handled() -> None:
    template = {f"note_{index}": field("lorem ipsum dolor " * 60) for index in range(3000)}
    deep: list[Any] = []
    cursor = deep
    for _ in range(100_000):
        cursor.append([])
        cursor = cursor[0]
    cursor.append("joana.lima@empresa.com.br")
    template["rows"] = field(deep)

    report, seconds = timed_scan(flow([node("Notes", class_name="NotesComponent", template=template)]))

    assert seconds < BIG_FLOW_SECONDS
    assert [f for f in report["findings"] if f["rule"] == "personal-data-in-flow"]


async def test_concurrent_scans_return_each_flows_own_report() -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    fake = FakeLangflow()
    ids = [f"0b0d6b8e-6a4e-4c32-9a51-{index:012d}" for index in range(40)]
    for index, flow_id in enumerate(ids):
        nodes = [node("PythonFunction", class_name="PythonFunctionComponent") for _ in range(index % 5)]
        fake.on("GET", f"/flows/{flow_id}", {**flow(nodes), "id": flow_id, "name": f"flow {index}"})

    async with client_scope(fake):
        reports = await asyncio.gather(*(scan_flow_security(flow_id) for flow_id in ids))

    for index, (flow_id, report) in enumerate(zip(ids, reports, strict=True)):
        assert report["flow"]["id"] == flow_id
        assert report["summary"]["total"] == index % 5
