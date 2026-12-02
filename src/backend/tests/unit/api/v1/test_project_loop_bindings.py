"""The harness Loop field reaches its baseline, discovery and draft validation through the shared project routes."""

from uuid import uuid4

from lfx.projects.builtin_slots import AGENTIC_LOOP

from tests.unit.api.v1.test_project_config_write_through import create_project, save_config

FIELD = {"field_name": "agentic_loop"}


async def test_the_loop_field_creates_discovers_and_checks_its_baseline(client, logged_in_headers):
    project = await create_project(client, logged_in_headers, name="Loop harness")
    baseline = await client.post(
        f"api/v1/projects/{project}/flow-baseline", params=FIELD, headers=logged_in_headers, json={}
    )
    assert baseline.status_code == 200, baseline.text
    flow = baseline.json()
    assert flow["folder_id"] == project
    assert flow["data"]["harness_contract"] == {"field_name": "agentic_loop", "slot": "AgenticLoop"}

    endpoint = f"api/v1/projects/{project}/flow-outputs/validate"
    valid = await client.post(endpoint, params=FIELD, headers=logged_in_headers, json={"data": flow["data"]})
    assert valid.status_code == 200, valid.text
    assert [output["output_name"] for output in valid.json()["outputs"]] == ["last_message"]
    unread = {
        "nodes": flow["data"]["nodes"],
        "edges": [e for e in flow["data"]["edges"] if e["data"]["sourceHandle"]["name"] != "last_message"],
    }
    invalid = (await client.post(endpoint, params=FIELD, headers=logged_in_headers, json={"data": unread})).json()
    assert (invalid["valid"], invalid["reason"]) == (False, AGENTIC_LOOP.validation_hint)

    created = await client.post("api/v1/flows/", headers=logged_in_headers, json=flow)
    assert created.status_code == 201, created.text
    listed = await client.get(f"api/v1/projects/{project}/flow-outputs", params=FIELD, headers=logged_in_headers)
    assert listed.status_code == 200, listed.text
    assert [(row["flow_id"], row["output_name"]) for row in listed.json()] == [(created.json()["id"], "last_message")]
    foreign = await client.get(f"api/v1/projects/{uuid4()}/flow-outputs", params=FIELD, headers=logged_in_headers)
    assert foreign.status_code == 404


async def test_the_loop_is_set_through_its_binding_and_a_value_is_refused(client, logged_in_headers):
    project = await create_project(client, logged_in_headers, name="Loop value")
    await save_config(client, logged_in_headers, project, {"agentic_loop": ""})  # what the form sends

    refused = await client.patch(
        f"api/v1/projects/{project}", json={"project_config": {"agentic_loop": "my-loop"}}, headers=logged_in_headers
    )

    assert refused.status_code == 422
    assert "flow_bindings.agentic_loop" in refused.json()["detail"]
