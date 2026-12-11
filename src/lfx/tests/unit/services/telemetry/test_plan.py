"""The send-time mapping keeps each payload name in one place and the data property within Amplitude's limit."""

import json

import pytest
from lfx.services.telemetry import plan
from lfx.services.telemetry.plan import (
    DATA_MAX_CHARS,
    DATA_PROPERTY,
    PLAN_ACCEPTED,
    PLAN_CHANGES,
    PlanChange,
    dump_data,
    identify_traits,
    to_plan_properties,
)


def test_data_is_compact_json_with_sorted_keys():
    assert dump_data({"runSeconds": 3, "devMode": False, "osVersion": "macOS-26.3"}) == (
        '{"devMode":false,"osVersion":"macOS-26.3","runSeconds":3}'
    )


def test_oversized_data_shortens_the_longest_string_and_keeps_the_rest():
    text = dump_data({"filteredModules": "openai," * 400, "numModules": 120, "devMode": True})

    data = json.loads(text)
    assert len(text) <= DATA_MAX_CHARS
    assert data["numModules"] == 120
    assert data["devMode"] is True
    assert ("openai," * 400).startswith(data["filteredModules"])


@pytest.mark.parametrize(("character", "expected_count"), [('"', 506), ("é", 168)])
def test_oversized_data_keeps_the_longest_prefix_after_json_escaping(character, expected_count):
    text = dump_data({"value": character * 1100})

    assert len(text) <= DATA_MAX_CHARS
    assert json.loads(text)["value"] == character * expected_count


def test_oversized_data_without_strings_drops_keys_until_it_fits():
    text = dump_data({f"key{i}": i for i in range(300)})

    assert len(text) <= DATA_MAX_CHARS
    assert isinstance(json.loads(text), dict)


def test_each_name_sits_in_one_block_and_in_one_set():
    seen: dict[str, str] = {}
    for index, change in enumerate(PLAN_CHANGES):
        sets = {
            "renames": set(change.renames),
            "data_keys": set(change.data_keys),
            "traits": set(change.traits),
            "stopped": set(change.stopped),
            "dropped": set(change.dropped),
        }
        for kind, names in sets.items():
            for name in names:
                where = f"block {index} {kind}"
                assert name not in seen, f"{name} is in {seen[name]} and in {where}"
                seen[name] = where


def test_every_block_is_applied_once():
    blocks = {
        name: value for name, value in vars(plan).items() if isinstance(value, PlanChange) and not name.startswith("_")
    }

    applied = [name for change in PLAN_CHANGES for name, block in blocks.items() if block is change]

    assert sorted(applied) == sorted(blocks)


def test_every_rename_goes_to_a_name_the_plan_accepts():
    accepted = set().union(*PLAN_ACCEPTED.values())

    for change in PLAN_CHANGES:
        assert set(change.renames.values()) <= accepted


def test_every_event_accepts_the_data_property():
    for names in PLAN_ACCEPTED.values():
        assert DATA_PROPERTY in names


def test_routes_each_name_by_its_set():
    change = PlanChange(
        renames={"componentSuccess": "successFlag"},
        data_keys={"runSeconds": "runSeconds"},
        traits=frozenset({"email"}),
        stopped=frozenset({"package"}),
        dropped=frozenset({"tool"}),
    )
    properties = {
        "componentSuccess": True,
        "runSeconds": 3,
        "email": "dev@example.com",
        "package": "lfx",
        "tool": "list_flows",
        "subProductTitle": "Langflow MCP",
    }

    assert to_plan_properties(properties, change) == {
        "successFlag": True,
        "tool": "list_flows",
        "subProductTitle": "Langflow MCP",
        DATA_PROPERTY: '{"runSeconds":3}',
    }
    assert identify_traits(properties, change) == {"email": "dev@example.com"}


def test_dropped_names_go_out_unchanged_and_in_order():
    properties = {"tool": "list_flows", "success": True, "ms": 120, "subProductTitle": "Langflow MCP"}

    outbound = to_plan_properties(properties, PlanChange(dropped=frozenset({"tool", "success", "ms"})))

    assert list(outbound.items()) == list(properties.items())
