import json
import re
from datetime import UTC, datetime

import httpx
from langchain_core.tools import StructuredTool
from lfx.custom import Component
from lfx.field_typing import Tool
from lfx.io import (
    DropdownInput,
    HandleInput,
    MultilineInput,
    Output,
    SecretStrInput,
    StrInput,
)
from lfx.schema import Data


class OSuiteGovernedActionComponent(Component):
    display_name = "OSuite Governed Action"
    name = "OSuiteGovernedAction"
    icon = "ShieldCheck"
    description = "Review a fixed tool call, execute after approval and reconcile a lost reply."
    inputs = [
        SecretStrInput(
            name="access_token",
            display_name="OSuite Connector Access Token",
            required=True,
        ),
        HandleInput(
            name="adapter",
            display_name="Trusted Adapter Tool",
            input_types=["Tool"],
            required=True,
            info="Requires lookup, bind, claim and execute modes.",
        ),
        StrInput(name="operation_id", display_name="Business Operation ID", required=True),
        MultilineInput(name="payload", display_name="Fixed Arguments (JSON object)", required=True),
        DropdownInput(
            name="mode",
            display_name="Mode",
            options=["Step", "Reconcile"],
            value="Step",
        ),
    ]
    outputs = [
        Output(name="result", display_name="Decision and Receipt", method="govern"),
        Output(name="tool", display_name="Tool", method="build_tool"),
    ]

    def build_tool(self) -> Tool:
        async def trigger() -> dict:
            return (await self.govern()).data

        return StructuredTool.from_function(
            name="osuite_governed_action",
            description="Run the operator-configured Step or Reconcile for a fixed proposal.",
            coroutine=trigger,
        )

    @staticmethod
    def _identifier(value):
        if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.:-]{0,127}", value):
            msg = "Invalid ID"
            raise ValueError(msg)
        return value

    @staticmethod
    def _allowed(data):
        return (
            data.get("status") == "running"
            and data.get("may_continue") is True
            and data.get("approved") is True
            and data.get("approval_required") is False
            and data.get("denied") is False
            and data.get("stop_reason", "") is None
            and not data.get("blocked")
        )

    async def _call(self, name, **args):
        token = self.access_token
        if hasattr(token, "get_secret_value"):
            token = token.get_secret_value()
        if not token or not token.strip():
            msg = "Missing connector token"
            raise ValueError(msg)
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.post(
                "https://studio.osuite.ai/api/connectors/osuite/mcp",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": args},
                },
            )
            response.raise_for_status()
            rpc = response.json()
        if (
            not isinstance(rpc, dict)
            or rpc.get("jsonrpc") != "2.0"
            or rpc.get("id") != 1
            or rpc.get("error")
            or not isinstance(result := rpc.get("result"), dict)
            or result.get("isError")
            or not isinstance(data := result.get("structuredContent"), dict)
            or data.get("ok") is False
            or self._identifier(data.get("action_id")) != args.get("action_id", data.get("action_id"))
        ):
            msg = "Unconfirmed OSuite response"
            raise ValueError(msg)
        return data

    async def govern(self) -> Data:
        operation = self._identifier(self.operation_id)
        adapter = self.adapter
        name = self._identifier(adapter.name)
        payload = self.payload
        args = json.loads(payload)
        if not isinstance(args, dict) or self.mode not in {"Step", "Reconcile"}:
            msg = "Expected a JSON object and a known mode"
            raise ValueError(msg)
        proposal = json.dumps(
            {"tool": name, "payload": payload},
            separators=(",", ":"),
            ensure_ascii=False,
        )

        async def invoke(mode, **fields):
            request = {"mode": mode, "operation_id": operation, **fields}
            result = await adapter.ainvoke({"request": json.dumps(request)})
            row = json.loads(result) if isinstance(result, str) else result
            if not isinstance(row, dict) or row.get("operation_id") != operation:
                msg = "Target ID mismatch"
                raise ValueError(msg)
            return row

        existing = await invoke("lookup")
        if existing.get("phase") == "absent":
            if self.mode == "Reconcile":
                return Data(data={"state": "unknown", "operation_id": operation})
            review = await self._call(
                "review_planned_work",
                goal=f"Review {name} for {operation}",
                proposed_action=name,
                action_kind="api",
                tool_input={
                    "operation_id": operation,
                    "arguments": args,
                    "proposal": proposal,
                },
            )
            action_id = review["action_id"]
            if not self._allowed(review) and review.get("stop_reason") not in {
                "pending_approval",
                "awaiting_more_approvals",
            }:
                return Data(
                    data={
                        "state": "stopped",
                        "action_id": action_id,
                        "reason": review.get("stop_reason"),
                    }
                )
            saved = await invoke("bind", action_id=action_id, proposal=proposal)
            if (
                saved.get("phase") != "bound"
                or saved.get("action_id") != action_id
                or saved.get("proposal") != proposal
            ):
                msg = "Concurrent or conflicting review"
                raise ValueError(msg)
            return Data(
                data={
                    "state": "requested",
                    "operation_id": operation,
                    "action_id": action_id,
                    "review_url": review.get("review_url"),
                }
            )
        if existing.get("proposal") != proposal:
            return Data(data={"state": "changed", "operation_id": operation})
        action_id = self._identifier(existing.get("action_id"))
        ref = {"operation_id": operation, "action_id": action_id}
        binding = {"action_id": action_id, "proposal": proposal}

        def confirmed_receipt(row) -> str | None:
            receipt = row.get("receipt")
            if (
                row.get("phase") == "completed"
                and row.get("proposal") == proposal
                and row.get("action_id") == action_id
                and isinstance(receipt, str)
                and receipt.strip()
            ):
                return receipt
            return None

        if existing.get("phase") != "bound" or self.mode == "Reconcile":
            receipt = confirmed_receipt(existing)
            outcome = {**ref, "state": "reconciled" if receipt else "unknown", "receipt": receipt}
            try:
                audit = await self._call("open_audit_record", action_id=action_id)
            except (httpx.HTTPError, OSError, ValueError):
                if not receipt:
                    raise
                return Data(data={**outcome, "audit_status": "unknown", "audit_error": True})
            return Data(data={**outcome, "audit_status": audit.get("status"), "replay_url": audit.get("replay_url")})
        decision = await self._call("check_if_approved", action_id=action_id)
        if not self._allowed(decision):
            return Data(
                data={
                    **ref,
                    "state": "stopped",
                    "reason": decision.get("stop_reason"),
                    "review_url": decision.get("review_url"),
                }
            )
        votes = decision.get("approval_progress") or {}
        required, granted = votes.get("required"), votes.get("granted")
        try:
            expiry = datetime.fromisoformat(votes.get("expires_at") or "")
            fresh = expiry > datetime.now(UTC)
        except (TypeError, ValueError):
            fresh = False
        if not fresh or type(required) is not int or type(granted) is not int or not 1 <= required <= granted:
            return Data(
                data={
                    **ref,
                    "state": "stopped",
                    "reason": "fresh_human_approval_required",
                }
            )
        claim = await invoke("claim", **binding)
        if (
            expiry <= datetime.now(UTC)
            or claim.get("phase") != "claimed"
            or claim.get("action_id") != action_id
            or claim.get("proposal") != proposal
            or not isinstance(claim.get("ticket"), str)
            or not claim["ticket"].strip()
        ):
            return Data(data={**ref, "state": "unknown"})

        async def invoke_for_receipt(mode, **fields) -> str | None:
            try:
                proof = await invoke(mode, **fields)
            except Exception:  # noqa: BLE001 - Adapter-specific errors after a claim can leave the effect unknown.
                return None
            return confirmed_receipt(proof)

        state = "completed"
        receipt = await invoke_for_receipt("execute", ticket=claim["ticket"], **binding)
        if not receipt:
            state = "reconciled"
            receipt = await invoke_for_receipt("lookup")
            if not receipt:
                return Data(data={**ref, "state": "unknown"})
        outcome = {**ref, "state": state, "receipt": receipt}
        try:
            report = await self._call(
                "record_final_outcome",
                action_id=action_id,
                outcome="completed",
                summary=f"Target confirmed {operation}",
                observation_basis="target_receipt",
                artifacts_created=[receipt],
            )
        except (httpx.HTTPError, OSError, ValueError):
            return Data(data={**outcome, "reported": None})
        return Data(
            data={
                **outcome,
                "reported": report.get("outcome_recorded") is True,
                "session_closed": report.get("session_closed") is True,
            }
        )
