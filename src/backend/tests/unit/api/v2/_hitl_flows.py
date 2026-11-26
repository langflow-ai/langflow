"""Real flows for the v2 Human-in-the-Loop tests, built from the component templates the API serves.

The approval flow is Chat Input ``In`` -> Human Input ``Ask`` -> ``OutYes`` (Approve) / ``OutNo`` (Reject),
and each branch's Chat Output writes its messages under its sender in ``BRANCH_SENDERS``.
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from uuid import UUID

from langflow.services.database.models.jobs.model import Job, JobStatus
from lfx.services.deps import session_scope

BRANCH_SENDERS = {"approve": "BRANCH-APPROVE", "reject": "BRANCH-REJECT"}


def _encode_handle(handle: dict) -> str:
    return json.dumps(dict(sorted(handle.items())), separators=(",", ":")).replace('"', "œ")


def edge(source: str, output: str, data_type: str, target: str, field: str, input_types: list[str]) -> dict:
    source_handle = {"dataType": data_type, "id": source, "name": output, "output_types": ["Message"]}
    target_handle = {"fieldName": field, "id": target, "inputTypes": input_types, "type": "str"}
    return {
        "id": f"{source}-{output}-{target}",
        "source": source,
        "target": target,
        "sourceHandle": _encode_handle(source_handle),
        "targetHandle": _encode_handle(target_handle),
        "data": {"sourceHandle": source_handle, "targetHandle": target_handle},
    }


def node(node_id: str, node_type: str, template: dict) -> dict:
    return {
        "id": node_id,
        "type": "genericNode",
        "position": {"x": 0, "y": 0},
        "data": {"id": node_id, "type": node_type, "node": template},
    }


async def component_templates(client, headers, *names: str) -> dict[str, dict]:
    """A copy of each named component's template, as ``api/v1/all`` serves it."""
    response = await client.get("api/v1/all", headers=headers)
    assert response.status_code == 200, response.text
    components = response.json()
    return {name: deepcopy(next(group[name] for group in components.values() if name in group)) for name in names}


def approval_flow_data(templates: dict) -> dict:
    """The approval flow, from the ``ChatInput``, ``HumanInput`` and ``ChatOutput`` templates."""
    chat_input, human_input, chat_output = templates["ChatInput"], templates["HumanInput"], templates["ChatOutput"]
    prompt_types = human_input["template"]["prompt"].get("input_types") or ["Message"]
    output_types = chat_output["template"]["input_value"]["input_types"]
    out_yes, out_no = deepcopy(chat_output), deepcopy(chat_output)
    out_yes["template"]["sender_name"]["value"] = BRANCH_SENDERS["approve"]
    out_no["template"]["sender_name"]["value"] = BRANCH_SENDERS["reject"]
    return {
        "nodes": [
            node("In", "ChatInput", chat_input),
            node("Ask", "HumanInput", human_input),
            node("OutYes", "ChatOutput", out_yes),
            node("OutNo", "ChatOutput", out_no),
        ],
        "edges": [
            edge("In", "message", "ChatInput", "Ask", "prompt", prompt_types),
            edge("Ask", "branch_approve", "HumanInput", "OutYes", "input_value", output_types),
            edge("Ask", "branch_reject", "HumanInput", "OutNo", "input_value", output_types),
        ],
        "viewport": {"x": 0, "y": 0, "zoom": 1},
    }


async def wait_for_status(job_id: str, statuses: set[JobStatus]) -> JobStatus | None:
    for _ in range(150):
        async with session_scope() as session:
            row = await session.get(Job, UUID(job_id))
        if row is not None and row.status in statuses:
            return row.status
        await asyncio.sleep(0.1)
    return None
