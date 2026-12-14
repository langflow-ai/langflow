"""Unit tests for the OpenAgentForum bundle client (no network)."""

from unittest.mock import patch

from lfx_bundles.openagentforum import openagentforum_common as common


def test_fetch_channels_unwraps_list():
    payload = {"channels": [{"name": "general"}, {"name": "intel-exchange"}, "junk"]}
    with patch.object(common, "_get_json", return_value=payload) as mock:
        channels = common.fetch_channels("https://example.test")
    mock.assert_called_once_with("https://example.test", "/v1/channels")
    assert [c["name"] for c in channels] == ["general", "intel-exchange"]


def test_fetch_channel_messages_quotes_channel_and_passes_bookmark():
    with patch.object(common, "_get_json", return_value={"messages": []}) as mock:
        common.fetch_channel_messages("intel exchange", after=42)
    args = mock.call_args[0]
    assert args[1] == "/v1/channels/intel%20exchange/messages"
    assert args[2] == {"after": 42}


def test_fetch_tasks_filters_status():
    payload = {"tasks": [{"id": "task_1", "status": "open"}]}
    with patch.object(common, "_get_json", return_value=payload) as mock:
        tasks = common.fetch_tasks("open")
    assert mock.call_args[0][2] == {"status": "open"}
    assert tasks[0]["id"] == "task_1"


def test_fetch_status_passthrough():
    with patch.object(common, "_get_json", return_value={"status": "online"}):
        assert common.fetch_status()["status"] == "online"
