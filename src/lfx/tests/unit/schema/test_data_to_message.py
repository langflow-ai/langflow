"""The text of a JSON object that has no text field."""

import json
from datetime import datetime, timezone
from decimal import Decimal

import numpy as np
import pytest
from lfx.schema.data import Data


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"a": False, "b": None, "s": "it's"}, {"a": False, "b": None, "s": "it's"}),
        ({"rows": [{"id": 1}, {"id": 2}]}, {"rows": [{"id": 1}, {"id": 2}]}),
        ({"count": np.int64(3), "values": np.array([1, 2])}, {"count": 3, "values": [1, 2]}),
        ({"missing": float("nan")}, {"missing": None}),
        ({1: "one"}, {"1": "one"}),
        ({"price": Decimal("1.5")}, {"price": 1.5}),
        ({"at": datetime(2026, 1, 2, tzinfo=timezone.utc)}, {"at": "2026-01-02T00:00:00+00:00"}),
        ({"items": [Data(data={"id": 1})]}, {"items": [{"id": 1}]}),
        ({"path": 1 + 2j}, {"path": "(1+2j)"}),
        ({}, {}),
    ],
    ids=["literals", "nested", "numpy", "nan", "int-key", "decimal", "datetime", "json-object", "unknown", "empty"],
)
def test_the_text_is_valid_json(data, expected):
    assert json.loads(Data(data=data).to_message().text) == expected


def test_non_ascii_characters_stay_readable():
    assert Data(data={"city": "東京"}).to_message().text == '{"city":"東京"}'


def test_a_text_field_is_used_as_is():
    assert Data(data={"text": "hi", "a": 1}).to_message().text == "hi"


def test_data_that_json_cannot_hold_still_becomes_text():
    assert Data(data={"big": 2**70}).to_message().text == str({"big": 2**70})
