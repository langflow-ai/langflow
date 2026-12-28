"""Eval tools and the startup filter that hides them when the server has evals off."""

from __future__ import annotations

import pytest
from lfx.mcp.server import client_scope
from lfx.mcp.tools._common import ToolCallError, ToolInputError

from tests.unit.mcp.fake_langflow import FakeLangflow, api_error

FLOW = "11111111-1111-4111-8111-111111111111"
DATASET = "88888888-8888-4888-8888-888888888888"
RUN = "99999999-9999-4999-8999-999999999999"


async def test_create_dataset_adds_its_items() -> None:
    from lfx.mcp.tools.evals import DatasetItem, create_dataset

    fake = FakeLangflow().on("POST", "/datasets/", {"id": DATASET, "name": "qa"})
    fake.on("POST", f"/datasets/{DATASET}/items", lambda request: request.json["items"])
    async with client_scope(fake):
        result = await create_dataset(
            "qa", [DatasetItem(input="2+2?", expected_output="4"), DatasetItem(input="free text")]
        )

    assert result == {"dataset_id": DATASET, "name": "qa", "items_added": 2}
    assert fake.sent("POST", f"/datasets/{DATASET}/items")[0].json == {
        "items": [{"input": "2+2?", "expected_output": "4"}, {"input": "free text"}]
    }


async def test_failed_items_report_the_created_dataset() -> None:
    from lfx.mcp.tools.evals import DatasetItem, create_dataset

    fake = FakeLangflow().on("POST", "/datasets/", {"id": DATASET, "name": "qa"})
    fake.on("POST", f"/datasets/{DATASET}/items", api_error(422, "too long"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=f"Dataset {DATASET} was created"):
            await create_dataset("qa", [DatasetItem(input="x")])


async def test_run_evaluation_creates_and_runs_in_one_call() -> None:
    from lfx.mcp.tools.evals import JudgeModel, run_evaluation

    fake = FakeLangflow().on("POST", "/evaluations", {"id": RUN, "evaluation_id": "e1", "status": "queued"})
    async with client_scope(fake):
        result = await run_evaluation(
            FLOW,
            DATASET,
            scorers=["contains", "llm_judge", "contains"],
            judge_model=JudgeModel(provider="OpenAI", name="m"),
        )

    request = fake.sent("POST", "/evaluations")[0]
    assert request.params == {"run": "true"}
    assert request.json["scorers"] == [
        {"type": "contains", "name": "contains"},
        {"type": "llm_judge", "name": "llm_judge", "config": {"model": [{"provider": "OpenAI", "name": "m"}]}},
    ]
    assert result["run_id"] == RUN


async def test_llm_judge_needs_a_model() -> None:
    from lfx.mcp.tools.evals import run_evaluation

    fake = FakeLangflow()
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="judge_model"):
            await run_evaluation(FLOW, DATASET, scorers=["llm_judge"])

    assert fake.requests == []


async def test_results_replace_non_finite_scores_and_filter_failures() -> None:
    from lfx.mcp.tools.evals import get_evaluation_results

    fake = FakeLangflow().on(
        "GET",
        f"/evaluation-runs/{RUN}",
        {"status": "completed", "summary": {"similarity": float("nan")}, "failed_items": 1},
    )
    fake.on(
        "GET",
        f"/evaluation-runs/{RUN}/results",
        {"total": 1, "items": [{"position": 2, "passed": False, "scores": {"s": float("inf")}, "input": "x" * 900}]},
    )
    async with client_scope(fake):
        result = await get_evaluation_results(RUN, only_failed=True)

    assert result["finished"] is True
    assert result["summary"] == {"similarity": None}
    assert result["items"][0]["scores"] == {"s": None}
    assert len(result["items"][0]["input"]) < 400
    assert result["errored_items"] == 1
    assert fake.sent("GET", f"/evaluation-runs/{RUN}/results")[0].params == {"page": 1, "size": 20, "passed": "false"}


async def test_a_missing_run_mentions_the_evals_flag() -> None:
    from lfx.mcp.tools.evals import get_evaluation_results

    fake = FakeLangflow()
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="LANGFLOW_FEATURE_EVALS"):
            await get_evaluation_results(RUN)


async def test_a_write_after_evals_are_turned_off_mentions_the_evals_flag() -> None:
    # A Langflow that serves its UI answers 405 to a POST on a route it did not mount.
    from lfx.mcp.tools.evals import DatasetItem, create_dataset, run_evaluation

    fake = FakeLangflow().on("POST", "/datasets/", api_error(405, "Method Not Allowed"))
    fake.on("POST", "/evaluations", api_error(405, "Method Not Allowed"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="evals are turned off"):
            await create_dataset("qa", [DatasetItem(input="x")])
        with pytest.raises(ToolCallError, match="evals are turned off"):
            await run_evaluation(FLOW, DATASET, scorers=["contains"])


@pytest.mark.parametrize(
    ("config", "hidden"),
    [
        ({"feature_flags": {"evals": False}}, {"create_dataset", "run_evaluation", "get_evaluation_results"}),
        ({"feature_flags": {"evals": True}}, set()),
        ({}, set()),
        (None, set()),
    ],
)
def test_startup_hides_eval_tools_only_when_the_server_says_evals_are_off(config, hidden) -> None:
    from lfx.mcp.startup import disabled_feature_tools

    assert disabled_feature_tools(config) == hidden


async def test_removed_tools_are_neither_listed_nor_callable() -> None:
    from lfx.mcp.startup import remove_tools
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("probe")

    @server.tool()
    async def run_evaluation() -> dict:
        return {}

    @server.tool()
    async def create_project() -> dict:
        return {}

    remove_tools(server, {"run_evaluation"})

    assert [tool.name for tool in await server.list_tools()] == ["create_project"]
    with pytest.raises(Exception, match="Unknown tool"):
        await server.call_tool("run_evaluation", {})
