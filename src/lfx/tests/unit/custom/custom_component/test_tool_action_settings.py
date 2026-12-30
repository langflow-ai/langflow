import copy

import pandas as pd
import pytest
from lfx.custom.custom_component.component import Component
from lfx.custom.utils import update_rebuilt_node
from lfx.io import MessageTextInput, Output
from lfx.schema.message import Message


class Tickets(Component):
    inputs = [MessageTextInput(name="ticket", display_name="Ticket", tool_mode=True)]
    outputs = [
        Output(display_name="Read", name="read", method="read_ticket"),
        Output(display_name="Close", name="close", method="close_ticket"),
        Output(display_name="Delete", name="delete", method="delete_ticket"),
    ]

    def __init__(self, offered: tuple[str, ...] | Exception, enabled: list[str] | None = None):
        super().__init__()
        self._offered = offered
        self._enabled = enabled

    @property
    def enabled_tools(self):
        return self._enabled

    async def _get_tools(self):
        if isinstance(self._offered, Exception):
            raise self._offered
        return [tool for tool in await super()._get_tools() if tool.name in self._offered]

    def read_ticket(self) -> Message:
        return Message(data={"text": self.ticket})

    def close_ticket(self) -> Message:
        return Message(data={"text": self.ticket})

    def delete_ticket(self) -> Message:
        return Message(data={"text": self.ticket})


def _node(component: Component) -> dict:
    return component.to_frontend_node()["data"]["node"]


def _rows(node: dict) -> list[dict]:
    return node["template"]["tools_metadata"]["value"]


@pytest.fixture
async def saved() -> dict:
    component = Tickets(("read_ticket", "close_ticket"))
    node = await component.run_and_validate_update_outputs(_node(component), "tool_mode", field_value=True)
    read, close = _rows(node)
    read["status"] = False
    close |= {"approval_actions": ["approve", "reject"], "name": "close", "description": "Closes a ticket for good."}
    return node


async def _refresh(component: Component, saved: dict) -> list[dict]:
    node = copy.deepcopy(saved)
    component.set_attributes({"tools_metadata": _rows(node)})
    return _rows(await component.run_and_validate_update_outputs(node, "tools_metadata", _rows(node)))


async def _update(component: Component, saved: dict) -> list[dict]:
    before = copy.deepcopy(saved)
    rows = _rows(await update_rebuilt_node(component, _node(component), saved))
    assert saved == before
    return rows


both_ways = pytest.mark.parametrize("answer", [_refresh, _update])


@both_ways
async def test_same_actions_keep_their_settings(answer, saved):
    assert await answer(Tickets(("read_ticket", "close_ticket")), saved) == _rows(saved)


@pytest.mark.parametrize("deferred", [False, True], ids=["list", "awaitable"])
async def test_sync_wrapper_keeps_settings_on_refresh_and_run(saved, deferred):
    offered = ("read_ticket", "close_ticket")
    tools = await Tickets(offered).to_toolkit()

    class WrappedTickets(Tickets):
        def _get_tools(self):
            return super()._get_tools() if deferred else tools

    rows = await _refresh(WrappedTickets(offered), saved)
    assert rows == _rows(saved)

    component = WrappedTickets(offered)
    component.set_attributes({"tools_metadata": pd.DataFrame(rows)})
    enabled = await component.to_toolkit()
    assert [(tool.name, tool.metadata["approval_actions"]) for tool in enabled] == [("close", ["approve", "reject"])]


@both_ways
async def test_a_new_action_leaves_the_others_as_they_are(answer, saved):
    *known, new = await answer(Tickets(("read_ticket", "close_ticket", "delete_ticket")), saved)

    assert known == _rows(saved)
    assert (new["name"], new["status"], new["approval_actions"]) == ("delete_ticket", True, [])


@both_ways
async def test_a_disabled_alias_cannot_disable_a_new_action(answer, saved):
    close = _rows(saved)[1]
    close.update(name="read_ticket", status=False)
    saved["template"]["tools_metadata"]["value"] = [close]

    offered = ("read_ticket", "close_ticket")
    rows = await answer(Tickets(offered), saved)
    assert [(row["tags"][0], row["status"]) for row in rows] == [("read_ticket", True), ("close_ticket", False)]

    component = Tickets(offered)
    component.set_attributes({"tools_metadata": pd.DataFrame(rows)})
    assert [(tool.tags[0], tool.name) for tool in await component.to_toolkit()] == [("read_ticket", "read_ticket")]


class LegacyTickets(Tickets):
    async def _get_tools(self):
        read, close = await super()._get_tools()
        close.tags = None
        return [read, close]


async def test_building_a_row_does_not_change_the_provider_tool():
    component = LegacyTickets(("read_ticket", "close_ticket"))
    _, tool = await component._get_tools()
    tool.metadata = None
    row = component._build_tool_data(tool)

    assert row["tags"] == ["close_ticket"]
    assert tool.tags is None
    assert tool.metadata is None


async def test_enabled_tools_also_works_before_the_canvas_has_saved_any_tags():
    component = LegacyTickets(("read_ticket", "close_ticket"), enabled=["read_ticket"])
    assert [tool.name for tool in await component.to_toolkit()] == ["read_ticket"]


@pytest.mark.parametrize("enabled", [False, True])
async def test_a_provider_without_tags_uses_the_name_on_the_canvas_and_in_a_run(enabled):
    offered = ("read_ticket", "close_ticket")
    component = LegacyTickets(offered, enabled=["read_ticket"])
    node = await component.run_and_validate_update_outputs(_node(component), "tool_mode", field_value=True)
    read, close = _rows(node)
    assert close["tags"] == ["close_ticket"]
    assert close["status"] is False
    read["approval_actions"] = ["approve"]
    if enabled:
        close.update(status=True, name="close", approval_actions=["approve", "reject"])

    runner = LegacyTickets(offered, enabled=["read_ticket"])
    runner.set_attributes({"tools_metadata": pd.DataFrame(_rows(node))})
    expected = {"read_ticket": ["approve"]}
    if enabled:
        expected["close"] = ["approve", "reject"]
    assert {tool.name: tool.metadata["approval_actions"] for tool in await runner.to_toolkit()} == expected


@both_ways
async def test_a_removed_action_leaves_the_others_as_they_are(answer, saved):
    assert await answer(Tickets(("close_ticket",)), saved) == _rows(saved)[1:]


@both_ways
@pytest.mark.parametrize("error", [TimeoutError(), ConnectionError(), ValueError("The server is not configured")])
async def test_actions_that_cannot_be_loaded_are_kept(answer, saved, error):
    assert await answer(Tickets(error), saved) == _rows(saved)


@both_ways
async def test_a_row_can_hold_only_what_it_sets(answer, saved):
    saved["template"]["tools_metadata"]["value"] = [{"tags": ["close_ticket"], "approval_actions": ["approve"]}]
    rows = await answer(Tickets(("read_ticket", "close_ticket")), saved)

    assert [(row["name"], row["status"], row["approval_actions"]) for row in rows] == [
        ("read_ticket", True, []),
        ("close_ticket", True, ["approve"]),
    ]


@pytest.mark.parametrize(
    "rows",
    [
        [
            {"name": "read_ticket", "tags": ["read_ticket"]},
            {"name": "close_ticket", "tags": ["close_ticket"], "approval_actions": ["approve"]},
        ],
        [{"tags": ["read_ticket"]}, {"tags": ["close_ticket"], "approval_actions": ["approve"]}],
        [{"tags": ["read_ticket"]}, {"tags": ["close_ticket"], "name": "", "approval_actions": ["approve"]}],
    ],
)
async def test_a_run_works_with_rows_that_were_kept_with_gaps(saved, rows):
    saved["template"]["tools_metadata"]["value"] = rows
    kept = await _refresh(Tickets(ConnectionError()), saved)
    component = Tickets(("read_ticket", "close_ticket"))
    component.set_attributes({"tools_metadata": pd.DataFrame(kept)})

    assert {tool.name: tool.metadata["approval_actions"] for tool in await component.to_toolkit()} == {
        "read_ticket": [],
        "close_ticket": ["approve"],
    }


no_tag = pytest.mark.parametrize("row", [{"name": "close", "approval_actions": ["approve"]}, "close_ticket"])


@no_tag
@pytest.mark.parametrize("offered", [("read_ticket", "close_ticket"), ConnectionError()])
async def test_a_row_without_a_tag_is_refused(saved, row, offered):
    _rows(saved)[1] = row
    with pytest.raises(ValueError, match="Saved tool actions must include tags"):
        await _refresh(Tickets(offered), saved)


@no_tag
async def test_update_leaves_out_a_row_without_a_tag(saved, row):
    _rows(saved)[1] = row
    rows = await _update(Tickets(("read_ticket", "close_ticket")), saved)

    assert [(row["name"], row["status"], row["approval_actions"]) for row in rows] == [
        ("read_ticket", False, []),
        ("close_ticket", True, []),
    ]


@both_ways
async def test_enabled_tools_decides_only_about_new_actions(answer, saved):
    component = Tickets(("read_ticket", "close_ticket", "delete_ticket"), enabled=["read_ticket"])

    assert [row["status"] for row in await answer(component, saved)] == [False, True, False]


@both_ways
@pytest.mark.parametrize("offered", [("read_ticket", "close_ticket"), ("close_ticket",), ()])
async def test_known_actions_do_not_load_provider_defaults(answer, saved, offered):
    class OfflineDefaults(Tickets):
        @property
        def enabled_tools(self):
            raise ConnectionError

    rows = await answer(OfflineDefaults(offered), saved)
    assert rows == [row for row in _rows(saved) if row["tags"][0] in offered]


@both_ways
@pytest.mark.parametrize("alias", [{}, {"name": ""}], ids=["missing", "cleared"])
async def test_a_tag_is_not_an_alias_after_an_outage(answer, saved, alias):
    class TaggedTickets(Tickets):
        async def _get_tools(self):
            tools = await super()._get_tools()
            tools[0].tags = ["ticket_v2"]
            return tools

    _rows(saved)[:] = [{"tags": ["ticket_v2"], "approval_actions": ["approve"], **alias}]
    assert await _refresh(Tickets(ConnectionError()), saved) == _rows(saved)
    [close] = await answer(TaggedTickets(("close_ticket",)), saved)
    assert close["name"] == "close_ticket"
    assert close["approval_actions"] == ["approve"]
