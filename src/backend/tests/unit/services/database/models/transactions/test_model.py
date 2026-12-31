import uuid
from datetime import datetime, timezone

import pytest
from langflow.services.database.models.transactions import model
from langflow.services.database.models.transactions.model import (
    TransactionBase,
    TransactionTable,
    transaction_writer_row,
)
from pydantic import BaseModel


class _NestedPayload(BaseModel):
    api_key: str
    code: str


def test_writer_reuses_only_the_owned_snapshot_of_plain_json(monkeypatch):
    monkeypatch.setattr(model, "get_max_text_length", lambda: 16)
    monkeypatch.setattr(model, "get_max_items_length", lambda: 2)
    source = {"items": [{"name": "x" * 16}, 2]}
    tx = TransactionBase(flow_id=uuid.uuid4(), vertex_id="vertex", inputs=source, status="success")
    row = transaction_writer_row(tx)
    assert row["inputs"] is tx.inputs
    source["items"][0]["name"] = "mutated"
    assert row["inputs"] == {"items": [{"name": "x" * 16}, 2]}


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"items": [{"number": 3, "ok": False, "float": 3.7, "value": None}], "label": "visible"},
        {"api_key": "short", "body": [{"db_password": "long-test-value", "code": "omit"}]},  # pragma: allowlist secret
        {"body": ({"nestedToken": "short", "code": "omit"},)},
        {"body": _NestedPayload(api_key="short", code="omit")},  # pragma: allowlist secret
        {"body": {"nested": ["x" * 50, "y", "z", "overflow"]}},
        {"values": [float("nan"), float("inf"), float("-inf")]},
        {"nested": {"value": datetime(2025, 1, 1, tzinfo=timezone.utc), "id": uuid.UUID(int=1)}},
    ],
)
def test_writer_row_matches_table_serialization(payload, monkeypatch):
    monkeypatch.setattr(model, "get_max_text_length", lambda: 16)
    monkeypatch.setattr(model, "get_max_items_length", lambda: 3)
    tx = TransactionBase(
        flow_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        session_id="session",
        vertex_id="vertex",
        target_id="target",
        inputs=payload,
        outputs={"result": payload},
        status="error",
        error="failure",
    )
    expected = TransactionTable(**tx.model_dump()).model_dump(mode="python")
    row = transaction_writer_row(tx)
    assert isinstance(row["id"], uuid.UUID)
    assert row["id"] != expected["id"]
    assert row == {**expected, "id": row["id"]}
    assert "short" not in str(row)
    assert "omit" not in str(row)


@pytest.mark.parametrize(
    ("key", "sensitive"),
    [
        ("prefixAPiKey", True),
        ("prefixPRIVATEKEY", True),
        ("prefixAccess-Key", True),
        ("prefix_access_key", True),
        ("prefixcredent\u0131al", True),  # Unicode dotless i matches re.IGNORECASE.
        ("prefixPASSWORD\n", True),
        ("prefixAUTH", True),
        ("max_tokens", False),
        ("my_credentials", False),
        ("authentication", False),
    ],
)
def test_sensitive_suffixes(key, sensitive):
    assert model._is_sensitive_key(key) is sensitive


def test_serialize_inputs_excludes_code_key():
    """Test that the code key is excluded from inputs when serializing."""
    # Create a TransactionBase object with inputs containing a code key
    transaction = TransactionBase(
        timestamp=datetime.now(timezone.utc),
        vertex_id="test-vertex",
        target_id="test-target",
        inputs={"param1": "value1", "param2": "value2", "code": "print('Hello, world!')"},
        outputs={"result": "success"},
        status="completed",
        flow_id=uuid.uuid4(),
    )

    # Get the serialized inputs
    serialized_inputs = transaction.serialize_inputs(transaction.inputs)

    # Verify that the code key is excluded
    assert "code" not in serialized_inputs
    assert "param1" in serialized_inputs
    assert "param2" in serialized_inputs
    assert serialized_inputs["param1"] == "value1"
    assert serialized_inputs["param2"] == "value2"


def test_serialize_inputs_handles_none():
    """Test that the serialize_inputs method handles None inputs."""
    # Create a TransactionBase object with None inputs
    transaction = TransactionBase(
        timestamp=datetime.now(timezone.utc),
        vertex_id="test-vertex",
        target_id="test-target",
        inputs=None,
        outputs={"result": "success"},
        status="completed",
        flow_id=uuid.uuid4(),
    )

    # Get the serialized inputs
    serialized_inputs = transaction.serialize_inputs(transaction.inputs)

    # Verify that None is returned
    assert serialized_inputs is None


def test_serialize_inputs_handles_non_dict():
    """Test that the serialize_inputs method handles non-dict inputs."""
    # Create a TransactionBase object with valid inputs
    transaction = TransactionBase(
        timestamp=datetime.now(timezone.utc),
        vertex_id="test-vertex",
        target_id="test-target",
        inputs={},  # Empty dict is valid
        outputs={"result": "success"},
        status="completed",
        flow_id=uuid.uuid4(),
    )

    # Call serialize_inputs directly with a non-dict value
    serialized_inputs = transaction.serialize_inputs("not a dict")

    # Verify that the input is returned as is
    assert serialized_inputs == "not a dict"


def test_serialize_inputs_handles_empty_dict():
    """Test that the serialize_inputs method handles empty dict inputs."""
    # Create a TransactionBase object with empty dict inputs
    transaction = TransactionBase(
        timestamp=datetime.now(timezone.utc),
        vertex_id="test-vertex",
        target_id="test-target",
        inputs={},
        outputs={"result": "success"},
        status="completed",
        flow_id=uuid.uuid4(),
    )

    # Get the serialized inputs
    serialized_inputs = transaction.serialize_inputs(transaction.inputs)

    # Verify that an empty dict is returned
    assert serialized_inputs == {}


@pytest.mark.asyncio
async def test_code_key_not_saved_to_database():
    """Test that the code key is not saved to the database."""
    # Create input data with a code key
    input_data = {"param1": "value1", "param2": "value2", "code": "print('Hello, world!')"}

    # Create a transaction with inputs containing a code key
    transaction = TransactionBase(
        timestamp=datetime.now(timezone.utc),
        vertex_id="test-vertex",
        target_id="test-target",
        inputs=input_data,
        outputs={"result": "success"},
        status="completed",
        flow_id=uuid.uuid4(),
    )

    # Verify that the code key is removed during transaction creation
    assert transaction.inputs is not None
    assert "code" not in transaction.inputs
    assert "param1" in transaction.inputs
    assert "param2" in transaction.inputs

    # Verify that the code key is excluded when serializing
    serialized_inputs = transaction.serialize_inputs(transaction.inputs)
    assert "code" not in serialized_inputs
    assert "param1" in serialized_inputs
    assert "param2" in serialized_inputs
