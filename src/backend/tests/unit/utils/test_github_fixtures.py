"""Exercise the GitHub fixture downloads without network access or real delays."""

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
    sleep.assert_called_once_with(1)


def test_flow_download_does_not_retry_a_missing_file():
    with (
        patch("requests.get", return_value=_response(404)) as get,
        patch("time.sleep") as sleep,
        pytest.raises(requests.HTTPError, match="404"),
    ):
        download_flow_from_github("missing", "1.1.1")

    get.assert_called_once()
    sleep.assert_not_called()


def test_flow_download_raises_the_last_error_after_bounded_retries():
    responses = [_response(503), _response(503), _response(504)]
    with (
        patch("requests.get", side_effect=responses) as get,
        patch("time.sleep") as sleep,
        pytest.raises(requests.HTTPError, match="504"),
    ):
        download_flow_from_github("example", "1.1.1")

    assert get.call_count == 3
    assert sleep.call_args_list == [call(1), call(2)]
