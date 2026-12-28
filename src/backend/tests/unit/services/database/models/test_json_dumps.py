from datetime import datetime, timezone
from uuid import UUID

from langflow.services.database.models.base import orjson_dumps


def test_sorted_dump_writes_iso_dates_uuid_strings_and_raw_non_ascii():
    flow = {
        "name": "Fluxo é 🚀",
        "id": UUID("12345678-1234-5678-1234-567812345678"),
        "updated_at": datetime(2024, 1, 2, 3, 4, 5, 123456, tzinfo=timezone.utc),
    }

    assert orjson_dumps(flow, sort_keys=True) == (
        "{\n"
        '  "id": "12345678-1234-5678-1234-567812345678",\n'
        '  "name": "Fluxo é 🚀",\n'
        '  "updated_at": "2024-01-02T03:04:05.123456+00:00"\n'
        "}"
    )


def test_compact_dump_keeps_insertion_order():
    assert orjson_dumps({"b": 1, "a": [1, 2]}, indent_2=False) == '{"b":1,"a":[1,2]}'


def test_default_serializes_unsupported_types():
    assert orjson_dumps({"s": {1}}, default=sorted, indent_2=False) == '{"s":[1]}'
