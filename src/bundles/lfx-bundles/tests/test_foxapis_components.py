"""Tests for the FoxAPIs bundle: request shapes, the background-job wait and error handling (no key, no network)."""

import json
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("lfx_bundles")

from lfx_bundles.foxapis import (
    FoxAPIsCompanySnapshotComponent,
    FoxAPIsEnrichPersonComponent,
    FoxAPIsExecutiveChangesComponent,
    FoxAPIsFederalContractAwardsComponent,
    FoxAPIsFindWorkEmailComponent,
    FoxAPIsFormDRaisesComponent,
    FoxAPIsLayoffsComponent,
)
from lfx_bundles.foxapis.foxapis_common import FoxAPIsError, call

KEY = "fxp_live_DEMO00000000000000000000000"  # the public demo key printed in the FoxAPIs docs
REQUEST = "lfx_bundles.foxapis.foxapis_common.httpx.request"

COMPONENTS = [
    FoxAPIsEnrichPersonComponent,
    FoxAPIsFindWorkEmailComponent,
    FoxAPIsCompanySnapshotComponent,
    FoxAPIsFormDRaisesComponent,
    FoxAPIsLayoffsComponent,
    FoxAPIsExecutiveChangesComponent,
    FoxAPIsFederalContractAwardsComponent,
]


def reply(status=200, payload=None, text=None):
    r = MagicMock()
    r.status_code = status
    r.text = json.dumps(payload) if text is None else text
    r.json.side_effect = lambda: json.loads(r.text)
    return r


@pytest.mark.parametrize("component_class", COMPONENTS)
def test_component_has_a_key_input_a_result_output_and_plain_text(component_class):
    names = [i.name for i in component_class.inputs]
    assert names[0] == "api_key"
    assert [o.name for o in component_class.outputs] == ["result"]
    assert component_class.description
    assert "_" not in component_class.display_name
    assert component_class.name.startswith("FoxAPIs")


def test_post_sends_bearer_key_and_leaves_empty_fields_out():
    with patch(REQUEST, return_value=reply(payload={"email": None})) as req:
        out = FoxAPIsFindWorkEmailComponent(api_key=KEY, website="example.com", person_name="").build_result()
    args, kwargs = req.call_args
    assert args == ("POST", "https://api.foxapis.com/v1/find_email")
    assert kwargs["headers"]["Authorization"] == f"Bearer {KEY}"
    assert kwargs["json"] == {"website": "example.com"}
    assert out.data == {"email": None}


def test_enrich_person_asks_for_the_light_mode():
    with patch(REQUEST, return_value=reply(payload={"name": "Jane Example"})) as req:
        FoxAPIsEnrichPersonComponent(api_key=KEY, person_name="Jane Example", company="Example").build_result()
    assert req.call_args.kwargs["json"] == {"name": "Jane Example", "company": "Example", "mode": "light"}


def test_get_component_sends_query_parameters_and_no_body():
    with patch(REQUEST, return_value=reply(payload={"rows": []})) as req:
        FoxAPIsLayoffsComponent(api_key=KEY, company="Example", state="CA", limit=3).build_result()
    args, kwargs = req.call_args
    assert args == ("GET", "https://api.foxapis.com/v1/layoffs/list")
    assert kwargs["params"] == {"company": "Example", "state": "CA", "limit": 3}
    assert kwargs["json"] is None


def test_company_snapshot_waits_for_the_job():
    answers = [
        reply(status=202, payload={"job_id": "j1"}),
        reply(payload={"status": "running"}),
        reply(payload={"status": "done", "result": {"name": "Example"}}),
    ]
    with patch(REQUEST, side_effect=answers) as req, patch("lfx_bundles.foxapis.foxapis_common.time.sleep"):
        out = FoxAPIsCompanySnapshotComponent(
            api_key=KEY, angle="supplier_contract", company_name="Example"
        ).build_result()
    assert [c.args[1] for c in req.call_args_list] == [
        "https://api.foxapis.com/v1/get_company_snapshot",
        "https://api.foxapis.com/v1/jobs/j1",
        "https://api.foxapis.com/v1/jobs/j1",
    ]
    assert out.data["status"] == "done"


def test_http_error_names_the_status():
    with (
        patch(REQUEST, return_value=reply(status=401, text='{"detail": "bad key"}')),
        pytest.raises(FoxAPIsError, match="401"),
    ):
        call(KEY, "GET", "/v1/layoffs/list")


def test_missing_key_is_a_plain_error_and_makes_no_request():
    with patch(REQUEST) as req, pytest.raises(FoxAPIsError, match="API key"):
        call("", "GET", "/v1/layoffs/list")
    req.assert_not_called()


def test_a_job_that_ends_in_error_raises_with_its_id_and_reason():
    answers = [
        reply(status=202, payload={"job_id": "j9"}),
        reply(payload={"status": "error", "error": "no such company", "credits_used": 0}),
    ]
    component = FoxAPIsCompanySnapshotComponent(api_key=KEY, angle="supplier_contract", company_name="Example")
    with (
        patch(REQUEST, side_effect=answers),
        patch("lfx_bundles.foxapis.foxapis_common.time.sleep"),
        pytest.raises(FoxAPIsError, match=r"j9.*no such company"),
    ):
        component.build_result()


def test_a_job_still_running_at_the_deadline_raises_and_names_the_job():
    answers = [reply(status=202, payload={"job_id": "j7"})] + [reply(payload={"status": "running"})] * 5
    with (
        patch(REQUEST, side_effect=answers),
        patch("lfx_bundles.foxapis.foxapis_common.time.sleep"),
        patch("lfx_bundles.foxapis.foxapis_common.time.monotonic", side_effect=[0, 1, 2, 100, 100, 100]),
        pytest.raises(FoxAPIsError, match=r"j7.*still running"),
    ):
        call(KEY, "POST", "/v1/get_company_snapshot", body={"angle": "supplier_contract"}, poll_seconds=10)


@pytest.mark.parametrize("component_class", COMPONENTS)
def test_component_keeps_the_base_run(component_class):
    assert "run" not in vars(component_class)
    assert component_class.outputs[0].method == "build_result"


def test_calling_a_component_directly_returns_its_result():
    with patch(REQUEST, return_value=reply(payload={"success": True, "email": "jane@example.com"})):
        results, _ = FoxAPIsFindWorkEmailComponent()(api_key=KEY, website="example.com")
    assert results["result"].data == {"success": True, "email": "jane@example.com"}
