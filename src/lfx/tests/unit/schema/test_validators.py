"""Unit tests for timestamp_to_str canonical UTC fast path and validation (#16268)."""

from datetime import datetime, timedelta, timezone

import pytest
from lfx.schema.message import Message
from lfx.schema.validators import timestamp_to_str


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-11-08 12:34:56.123456 UTC", "2026-11-08 12:34:56.123456 UTC"),
        ("  2026-11-08 12:34:56.123456 UTC  ", "2026-11-08 12:34:56.123456 UTC"),
        ("2024-02-29 23:59:59.999999 UTC", "2024-02-29 23:59:59.999999 UTC"),
        ("2000-02-29 00:00:00.000000 UTC", "2000-02-29 00:00:00.000000 UTC"),
    ],
)
def test_canonical_utc_strings_pass_fast_path(raw: str, expected: str) -> None:
    assert timestamp_to_str(raw) == expected


@pytest.mark.parametrize(
    "invalid",
    [
        "2026-02-29 12:00:00.000000 UTC",  # non-leap year
        "1900-02-29 12:00:00.000000 UTC",  # century non-leap year
        "2026-04-31 12:00:00.000000 UTC",  # 30-day month
        "2026-13-01 12:00:00.000000 UTC",  # invalid month
        "2026-00-01 12:00:00.000000 UTC",  # zero month
        "2026-01-00 12:00:00.000000 UTC",  # zero day
        "0000-01-01 12:00:00.000000 UTC",  # year 0
        "2026-11-08 24:00:00.000000 UTC",  # invalid hour
        "2026-11-08 12:60:00.000000 UTC",  # invalid minute
        "2026-11-08 12:00:60.000000 UTC",  # invalid second
        "2026-11-08 12:00:00.000000 PST",  # unsupported tz
        "not-a-timestamp",
    ],
)
def test_impossible_and_invalid_timestamps_still_raise(invalid: str) -> None:
    with pytest.raises(ValueError, match="Invalid timestamp format"):
        timestamp_to_str(invalid)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-11-08 12:34:56.123 UTC", "2026-11-08 12:34:56.123000 UTC"),
        ("2026-11-08T01:30:00.500000+05:30", "2026-11-07 20:00:00.500000 UTC"),
        ("2026-11-08T23:30:00-02:00", "2026-11-09 01:30:00.000000 UTC"),
        ("2026-11-08T12:34:56", "2026-11-08 12:34:56.000000 UTC"),
        ("2026-11-08 12:34:56", "2026-11-08 12:34:56.000000 UTC"),
    ],
)
def test_noncanonical_accepted_formats_preserve_normalization(raw: str, expected: str) -> None:
    assert timestamp_to_str(raw) == expected


def test_naive_and_aware_datetimes_normalize_to_utc() -> None:
    naive = datetime(2026, 11, 8, 12, 34, 56, 123456)  # noqa: DTZ001
    aware = datetime(2026, 11, 8, 1, 30, 0, 500000, tzinfo=timezone(timedelta(hours=5, minutes=30)))

    assert timestamp_to_str(naive) == "2026-11-08 12:34:56.123456 UTC"
    assert timestamp_to_str(aware) == "2026-11-07 20:00:00.500000 UTC"


def test_repeated_message_model_dump_preserves_canonical_timestamp() -> None:
    msg = Message(text="hello", timestamp="2026-11-08 12:34:56.123456 UTC")
    first = msg.model_dump()
    second = msg.model_dump()
    assert first["timestamp"] == "2026-11-08 12:34:56.123456 UTC"
    assert second["timestamp"] == "2026-11-08 12:34:56.123456 UTC"
