"""Exercise GitHub fixture downloads without network access or real delays."""

from unittest.mock import call, patch

import pytest
import requests

from tests.integration.utils import download_component_from_github, download_flow_from_github


def _response(status: int, body: bytes = b"") -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body
    return response


@pytest.mark.parametrize("status", [502, 503, 504])
def test_component_download_recovers_from_gateway_errors(status):
    responses = [_response(status), _response(200, b"class Example: pass")]
    with patch("requests.get", side_effect=responses) as get, patch("time.sleep") as sleep:
        component = download_component_from_github("data", "URL", "1.0.19")

    assert component._code == "class Example: pass"
    url = "https://raw.githubusercontent.com/langflow-ai/langflow/v1.0.19/src/backend/base/langflow/components/data/URL.py"
    assert get.call_args_list == [call(url, timeout=10)] * 2
    sleep.assert_called_once()


def test_flow_download_recovers_after_three_consecutive_503s():
    responses = [_response(503) for _ in range(3)] + [_response(200, b'{"data": {}}')]
    with patch("requests.get", side_effect=responses) as get, patch("time.sleep") as sleep:
        flow = download_flow_from_github("example", "1.1.1")

    assert flow.json == {"data": {}}
    assert get.call_count == 4
    delays = [pause.args[0] for pause in sleep.call_args_list]
    assert len(delays) == 3
    assert 0 < delays[0] < delays[1] < delays[2]
    assert 12 <= sum(delays) <= 15


@pytest.mark.parametrize("error_type", [requests.ConnectionError, requests.Timeout])
def test_component_download_recovers_from_transport_errors(error_type):
    responses = [error_type("transient failure"), _response(200, b"class Example: pass")]
    with patch("requests.get", side_effect=responses) as get, patch("time.sleep") as sleep:
        component = download_component_from_github("data", "URL", "1.0.19")

    assert component._code == "class Example: pass"
    assert get.call_count == 2
    sleep.assert_called_once()


@pytest.mark.parametrize("status", [403, 404, 429])
def test_flow_download_does_not_retry_client_errors(status):
    with (
        patch("requests.get", return_value=_response(status)) as get,
        patch("time.sleep") as sleep,
        pytest.raises(requests.HTTPError, match=str(status)),
    ):
        download_flow_from_github("missing", "1.1.1")

    get.assert_called_once()
    sleep.assert_not_called()


def test_flow_download_raises_the_last_error_after_bounded_retries():
    responses = [_response(503), _response(503), _response(503), _response(504)]
    with (
        patch("requests.get", side_effect=responses) as get,
        patch("time.sleep") as sleep,
        pytest.raises(requests.HTTPError, match="504"),
    ):
        download_flow_from_github("example", "1.1.1")

    assert get.call_count == 4
    assert sleep.call_count == 3


def test_flow_download_raises_timeout_after_bounded_retries():
    with (
        patch("requests.get", side_effect=requests.Timeout("timed out")) as get,
        patch("time.sleep") as sleep,
        pytest.raises(requests.Timeout, match="timed out"),
    ):
        download_flow_from_github("example", "1.1.1")

    assert get.call_count == 4
    assert sleep.call_count == 3
