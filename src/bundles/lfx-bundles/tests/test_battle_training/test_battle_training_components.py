"""Unit tests for the Battle Training components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.get``, so the tests exercise the
real endpoint selection, parameters and error handling of the client without
touching the network.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.battle_training.battle_training_bot import BattleTrainingBotComponent
from lfx_bundles.battle_training.battle_training_common import API_BASE_URL
from lfx_bundles.battle_training.battle_training_ladder import BattleTrainingLadderComponent
from lfx_bundles.battle_training.battle_training_matches import BattleTrainingMatchesComponent

LADDER_ENTRIES = [
    {
        "rank": 1,
        "rank_delta": 2,
        "bot": "alpha",
        "handle": "alice",
        "agent": "claude-code",
        "model": "model-a",
        "rating": 2100,
        "games": 80,
        "wins": 40,
        "losses": 10,
        "draws": 30,
        "house": False,
        "active": True,
    },
    {
        "rank": 2,
        "rank_delta": -1,
        "bot": "house-starter",
        "handle": "house",
        "agent": "starter",
        "model": None,
        "rating": 850,
        "games": 300,
        "wins": 90,
        "losses": 100,
        "draws": 110,
        "house": True,
        "active": True,
    },
]

BOT_BODY = {
    "name": "house-starter",
    "handle": "house",
    "agent": "starter",
    "model": None,
    "house": True,
    "theater": "armor",
    "honours": [],
    "versions": [
        {"label": "starter-2", "active": False, "rating": 1200, "games": 0},
        {
            "label": "starter-3",
            "active": True,
            "rating": 850,
            "score": 800,
            "games": 300,
            "wins": 90,
            "losses": 100,
            "draws": 110,
            "smoke_ok": True,
        },
    ],
}

MATCHES = [
    {
        "id": "m_abc",
        "ladder": "public",
        "status": "done",
        "reason": "set 0-2",
        "winner": 1,
        "score": [100, 900],
        "ticks": 4000,
        "seed": 42,
        "replay_url": "https://api.battle.training/api/replays/m_abc.jsonl",
        "watch_url": "https://battle.training/watch?match=m_abc",
        "a": {"bot": "alpha", "handle": "alice"},
        "b": {"bot": "beta", "handle": "bob"},
    },
    {
        "id": "m_def",
        "ladder": "public",
        "status": "done",
        "reason": "set 1-1",
        "winner": None,
        "score": [500, 500],
        "ticks": 5000,
        "seed": 43,
        "replay_url": "https://api.battle.training/api/replays/m_def.jsonl",
        "watch_url": "https://battle.training/watch?match=m_def",
        "a": {"bot": "alpha", "handle": "alice"},
        "b": {"bot": "gamma", "handle": "carol"},
    },
]


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _ladder(**values) -> BattleTrainingLadderComponent:
    component = BattleTrainingLadderComponent()
    component.set(**values)
    return component


def _bot(**values) -> BattleTrainingBotComponent:
    component = BattleTrainingBotComponent()
    component.set(**{"bot_name": "house-starter", **values})
    return component


def _matches(**values) -> BattleTrainingMatchesComponent:
    component = BattleTrainingMatchesComponent()
    component.set(**values)
    return component


@pytest.mark.unit
@pytest.mark.parametrize(
    "component_class",
    [BattleTrainingLadderComponent, BattleTrainingBotComponent, BattleTrainingMatchesComponent],
)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize(
    "component_class",
    [BattleTrainingLadderComponent, BattleTrainingBotComponent, BattleTrainingMatchesComponent],
)
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "BattleTraining"
    assert "api.battle.training" in component.documentation


@pytest.mark.unit
class TestBattleTrainingLadder:
    def test_ladder_returns_ranked_rows(self) -> None:
        with patch("httpx.Client.get", return_value=_response(json_body={"entries": LADDER_ENTRIES})) as get:
            data = _ladder(max_results=1).ladder()

        assert get.call_args.args[0] == f"{API_BASE_URL}/api/ladder"
        assert len(data) == 1
        assert data[0].data["rank"] == 1
        assert data[0].data["bot"] == "alpha"
        assert data[0].data["rating"] == 2100

    def test_ladder_clamps_max_results(self) -> None:
        with patch("httpx.Client.get", return_value=_response(json_body={"entries": LADDER_ENTRIES})):
            data = _ladder(max_results=0).ladder()

        assert len(data) == 1

    def test_ladder_missing_entries_is_an_error_row(self) -> None:
        with patch("httpx.Client.get", return_value=_response(json_body={})):
            data = _ladder().ladder()

        assert len(data) == 1
        assert "entries list" in data[0].data["error"]

    def test_ladder_http_error_is_an_error_row(self) -> None:
        with patch("httpx.Client.get", return_value=_response(429, json_body={"error": "slow down"})):
            data = _ladder().ladder()

        assert "rate limit" in data[0].data["error"]


@pytest.mark.unit
class TestBattleTrainingBot:
    def test_bot_flattens_active_version(self) -> None:
        with patch("httpx.Client.get", return_value=_response(json_body=BOT_BODY)) as get:
            result = _bot().bot_data()

        assert get.call_args.args[0] == f"{API_BASE_URL}/api/bots/house-starter"
        assert result.data["name"] == "house-starter"
        assert result.data["version_label"] == "starter-3"
        assert result.data["version_rating"] == 850
        assert result.data["url"] == "https://battle.training/bots/house-starter"

    def test_bot_name_is_quoted_as_one_path_segment(self) -> None:
        with patch("httpx.Client.get", return_value=_response(json_body=BOT_BODY)) as get:
            _bot(bot_name="../ladder").bot_data()

        assert get.call_args.args[0] == f"{API_BASE_URL}/api/bots/..%2Fladder"

    def test_bot_requires_a_name(self) -> None:
        with patch("httpx.Client.get") as get:
            result = _bot(bot_name="  ").bot_data()

        get.assert_not_called()
        assert result.data["error"] == "Enter a bot name."

    def test_bot_not_found_is_an_error(self) -> None:
        with patch("httpx.Client.get", return_value=_response(404, json_body={"error": "not_found"})):
            result = _bot(bot_name="nope").bot_data()

        assert "could not find" in result.data["error"]

    @pytest.mark.parametrize("bot_name", [".", ".."])
    def test_dot_only_bot_name_is_rejected_without_a_request(self, bot_name: str) -> None:
        with patch("httpx.Client.get") as get:
            result = _bot(bot_name=bot_name).bot_data()

        get.assert_not_called()
        assert result.data["error"] == "Enter a valid bot name."

    def test_bot_unexpected_profile_shape_is_an_error(self) -> None:
        with patch("httpx.Client.get", return_value=_response(json_body={})):
            result = _bot().bot_data()

        assert "unexpected bot profile shape" in result.data["error"]


@pytest.mark.unit
class TestBattleTrainingMatches:
    def test_matches_flatten_sides_and_winner(self) -> None:
        with patch("httpx.Client.get", return_value=_response(json_body={"matches": MATCHES})) as get:
            data = _matches(max_results=10).matches()

        assert get.call_args.args[0] == f"{API_BASE_URL}/api/matches"
        assert get.call_args.kwargs["params"] == {"limit": 10}
        assert data[0].data["bot_a"] == "alpha"
        assert data[0].data["bot_b"] == "beta"
        assert data[0].data["winner"] == "beta"
        assert data[0].data["score_b"] == 900
        assert data[1].data["winner"] is None

    def test_matches_bot_filter_is_passed_through(self) -> None:
        with patch("httpx.Client.get", return_value=_response(json_body={"matches": MATCHES})) as get:
            _matches(bot_name="alpha", max_results=5).matches()

        assert get.call_args.kwargs["params"] == {"limit": 5, "bot": "alpha"}

    def test_matches_timeout_is_an_error_row(self) -> None:
        with patch("httpx.Client.get", side_effect=httpx.TimeoutException("timed out")):
            data = _matches(timeout=3).matches()

        assert "timed out after 3 seconds" in data[0].data["error"]
