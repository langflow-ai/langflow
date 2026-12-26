import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.tools import StructuredTool
from lfx_bundles.osuite import OSuiteGovernedActionComponent

pytestmark = pytest.mark.asyncio


@pytest.fixture
def configured_action(monkeypatch):
    flags = SimpleNamespace(
        sends=0,
        reports=0,
        lost=False,
        missing=False,
        stale=False,
        denied=False,
        pending=False,
        no_vote=False,
        lost_report=False,
        lost_audit=False,
        bad_receipt=False,
    )
    row = {"operation_id": "job1", "phase": "absent"}

    async def target(request: str) -> str:
        """Bind the reviewed proposal and allow one dispatch."""
        msg = json.loads(request)
        assert msg["operation_id"] == row["operation_id"]
        mode = msg["mode"]
        if mode == "bind" and row["phase"] == "absent":
            row.update(action_id=msg["action_id"], proposal=msg["proposal"], phase="bound")
        if mode == "claim" and row["phase"] == "bound":
            assert (msg["action_id"], msg["proposal"]) == (
                row["action_id"],
                row["proposal"],
            )
            row["phase"] = "sent"
            return json.dumps({**row, "phase": "claimed", "ticket": "one-use"})
        if mode == "execute":
            flags.sends += 1
            assert msg["ticket"] == "one-use"
            assert row["phase"] == "sent"
            if not flags.missing:
                row.update(phase="completed", receipt="receipt1")
            if flags.bad_receipt:
                row["action_id"] = "other"
            if flags.lost:
                raise TimeoutError
        return json.dumps(row)

    async def post(_client, url, *, headers, json):
        assert url == "https://studio.osuite.ai/api/connectors/osuite/mcp"
        assert headers["Authorization"] == "Bearer <TOKEN>"
        assert json["method"] == "tools/call"
        tool = json["params"]["name"]
        review = tool == "review_planned_work"
        if tool == "open_audit_record" and flags.lost_audit:
            msg = "Audit unavailable"
            raise httpx.ReadTimeout(msg)
        if tool == "record_final_outcome":
            flags.reports += 1
            if flags.lost_report:
                raise TimeoutError
        pending = review or flags.pending
        data = {
            "action_id": "wrong" if flags.stale else "act_1",
            "may_continue": not pending,
            "denied": flags.denied,
            "approved": True,
            "status": "running",
            "approval_required": pending,
            "approval_progress": None
            if flags.no_vote
            else {"required": 1, "granted": 1, "expires_at": "2099-01-01T00:00:00Z"},
            "stop_reason": "pending_approval" if pending else None,
            "outcome_recorded": True,
            "session_closed": True,
        }
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "id": json["id"],
                "jsonrpc": "2.0",
                "result": {"structuredContent": data},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    adapter = StructuredTool.from_function(coroutine=target)

    def component(payload="{}", mode="Step"):
        placeholder = "<TOKEN>"
        return OSuiteGovernedActionComponent(
            access_token=placeholder,
            adapter=adapter,
            operation_id="job1",
            payload=payload,
            mode=mode,
        )

    return component, flags


@pytest.fixture
def flow(configured_action):
    component, flags = configured_action

    async def step(payload="{}", mode="Step"):
        return (await component(payload, mode).govern()).data

    return step, flags


class TestOSuiteGovernedAction:
    async def test_tool_only_triggers_fixed_proposal(self, configured_action):
        component, flags = configured_action
        action = component()
        output = action.get_output("tool")
        assert output.types == ["Tool"]
        tool = getattr(action, output.method)()
        assert tool.args == {}
        assert (await tool.ainvoke({}))["state"] == "requested"
        overrides = {
            "operation_id": "other",
            "payload": '{"account":"9902"}',
            "mode": "Reconcile",
            "adapter": "other",
            "access_token": "other",
        }
        result = await tool.ainvoke(overrides)
        assert result["operation_id"] == "job1"
        assert result["receipt"] == "receipt1"
        assert flags.sends == flags.reports == 1

    @pytest.mark.parametrize("mode", ["Step", "Reconcile"])
    async def test_audit_failure_preserves_confirmed_receipt(self, flow, mode):
        step, flags = flow
        await step()
        flags.lost_report = True
        assert (await step())["reported"] is None
        flags.lost_audit = True
        result = await step(mode=mode)
        assert result["state"] == "reconciled"
        assert result["receipt"] == "receipt1"
        assert result["audit_error"] is True
        assert result["audit_status"] == "unknown"
        assert result.get("reported") is None
        assert flags.sends == flags.reports == 1

    async def test_audit_failure_without_receipt_does_not_confirm_work(self, flow):
        step, flags = flow
        await step()
        flags.lost_audit = True
        with pytest.raises(httpx.ReadTimeout, match="Audit unavailable"):
            await step(mode="Reconcile")
        assert flags.sends == flags.reports == 0

    @pytest.mark.parametrize(
        ("approved", "changed"),
        [
            ('{"account":"4417"}', '{"account":"9902"}'),
            ('{"role":"reader"}', '{"role":"admin"}'),
            ('{"to":"company vault"}', '{"to":"personal bucket"}'),
            ('{"v":"1.4.2","to":"staging"}', '{"v":"1.4.2","to":"production"}'),
            ('{"width":88,"hooks":true}', '{"width":88,"hooks":false}'),
        ],
        ids=["supplier", "access", "export", "deploy", "agent_config"],
    )
    async def test_lost_reply(self, flow, approved, changed):
        step, flags = flow
        assert (await step(approved))["state"] == "requested"
        assert (await step(changed))["state"] == "changed"
        assert flags.sends == 0
        flags.lost = True
        result = await step(approved)
        assert result["state"] == "reconciled"
        assert result["reported"]
        assert (await step(approved))["receipt"] == "receipt1"
        assert flags.sends == flags.reports == 1

    async def test_hold_denial_and_wrong_action(self, flow):
        step, flags = flow
        await step()
        flags.pending = True
        assert (await step())["state"] == "stopped"
        flags.pending = False
        flags.no_vote = True
        assert (await step())["state"] == "stopped"
        flags.no_vote = False
        flags.denied = True
        assert (await step())["state"] == "stopped"
        flags.stale = True
        with pytest.raises(ValueError, match="Unconfirmed"):
            await step()
        assert flags.sends == 0

    async def test_read_only_and_competing_workers(self, flow):
        step, flags = flow
        assert (await step(mode="Reconcile"))["state"] == "unknown"
        await step()
        await asyncio.gather(step(), step())
        assert flags.sends == 1
        assert (await step(mode="Reconcile"))["state"] == "reconciled"

    async def test_unknown(self, flow):
        step, flags = flow
        await step()
        flags.lost = flags.missing = True
        assert (await step())["state"] == "unknown"
        assert (await step())["state"] == "unknown"
        assert (flags.sends, flags.reports) == (1, 0)

    async def test_wrong_receipt(self, flow):
        step, flags = flow
        await step()
        flags.bad_receipt = True
        assert (await step())["state"] == "unknown"
        assert flags.reports == 0

    async def test_report_loss(self, flow):
        step, flags = flow
        await step()
        flags.lost_report = True
        result = await step()
        assert result["state"] == "completed"
        assert result["reported"] is None
        assert (await step())["state"] == "reconciled"
        assert flags.sends == flags.reports == 1
