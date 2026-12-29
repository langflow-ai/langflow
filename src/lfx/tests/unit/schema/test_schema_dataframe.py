import json

import pandas as pd
import pytest
from langchain_core.documents import Document
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame


@pytest.fixture
def sample_dataframe():
    """Create a sample DataFrame for testing."""
    return pd.DataFrame({"name": ["John", "Jane"], "text": ["name is John", "name is Jane"]})


@pytest.fixture
def dataframe_with_metadata():
    """Create a DataFrame instance with metadata for testing."""
    data_df = pd.DataFrame({"name": ["John", "Jane"], "text": ["name is John", "name is Jane"]})
    return DataFrame(data_df)


class TestDataFrameSchema:
    def test_to_data_list(self, sample_dataframe):
        """Test conversion of DataFrame to list of Data objects."""
        data_frame = DataFrame(sample_dataframe)
        data_list = data_frame.to_data_list()
        assert isinstance(data_list, list)
        assert all(isinstance(item, Data) for item in data_list)
        assert len(data_list) == len(sample_dataframe)
        assert data_list[0].data["name"] == "John"
        assert data_list[0].data["text"] == "name is John"

    def test_add_row(self, sample_dataframe):
        """Test adding a single row to DataFrame."""
        data_frame = DataFrame(sample_dataframe)
        # Test adding dict
        new_df = data_frame.add_row({"name": "Bob", "text": "name is Bob"})
        assert len(new_df) == len(sample_dataframe) + 1
        assert new_df.iloc[-1]["name"] == "Bob"
        assert new_df.iloc[-1]["text"] == "name is Bob"

        # Test adding Data object
        data_obj = Data(data={"name": "Alice", "text": "name is Alice"})
        new_df = data_frame.add_row(data_obj)
        assert len(new_df) == len(sample_dataframe) + 1
        assert new_df.iloc[-1]["name"] == "Alice"
        assert new_df.iloc[-1]["text"] == "name is Alice"

    def test_add_rows(self, sample_dataframe):
        """Test adding multiple rows to DataFrame."""
        data_frame = DataFrame(sample_dataframe)
        new_rows = [{"name": "Bob", "text": "name is Bob"}, Data(data={"name": "Alice", "text": "name is Alice"})]
        new_df = data_frame.add_rows(new_rows)
        assert len(new_df) == len(sample_dataframe) + 2
        assert new_df.iloc[-2:]["name"].tolist() == ["Bob", "Alice"]
        assert new_df.iloc[-2:]["text"].tolist() == ["name is Bob", "name is Alice"]

    def test_to_lc_document(self, dataframe_with_metadata):
        documents = dataframe_with_metadata.to_lc_documents()
        assert isinstance(documents, list)
        assert all(isinstance(doc, Document) for doc in documents)
        expected_documents_len = 2
        assert len(documents) == expected_documents_len
        assert documents[0].page_content == "name is John"
        assert documents[0].metadata == {"name": "John"}
        assert documents[1].page_content == "name is Jane"

    def test_bool_operator(self):
        """Test boolean operator behavior."""
        empty_df = DataFrame()
        assert not bool(empty_df)

        non_empty_df = DataFrame({"name": ["John"], "text": ["name is John"]})
        assert bool(non_empty_df)

    @pytest.mark.parametrize("metadata_column", [0, ("source", "id"), None, "source"])
    def test_smart_column_order_preserves_column_labels(self, metadata_column):
        """Keep non-string metadata labels while ordering content and system columns."""
        data_frame = DataFrame(
            {
                metadata_column: ["value"],
                "session_id": ["s1"],
                "TEXT": ["hello"],
                "_trace": ["t1"],
                "category": ["news"],
            }
        )
        original_columns = list(data_frame.columns)

        ordered = data_frame.smart_column_order()

        assert list(ordered.columns) == ["TEXT", metadata_column, "category", "session_id", "_trace"]
        assert ordered.iloc[0].tolist() == ["hello", "value", "news", "s1", "t1"]
        assert list(data_frame.columns) == original_columns

    @pytest.mark.parametrize(
        "builder",
        [
            lambda: DataFrame([{None: "v1", "text": "hello"}, {None: "v2", "text": "world"}]),
            lambda: DataFrame([Data(data={None: "v1", "text": "hello"}), Data(data={None: "v2", "text": "world"})]),
            lambda: DataFrame({None: ["v1"], "text": ["hello"]}, columns=[None, "text"]),
            lambda: DataFrame(pd.DataFrame([["v1", "hello"]], columns=pd.Index([None, "text"], dtype=object))),
        ],
        ids=["list_of_dicts", "list_of_data", "explicit_columns", "pandas_dataframe"],
    )
    def test_none_column_label_preserved_across_constructors(self, builder):
        """Keep None column labels intact under pandas 2 and pandas 3 string inference."""
        table = builder()
        assert list(table.columns) == [None, "text"]
        ordered = table.smart_column_order()
        assert list(ordered.columns) == ["text", None]

    def test_slicing_and_copy_preserve_table_metadata_and_isolation(self):
        """Preserve custom text_key/default_value across slices while isolating mutations."""
        table = DataFrame(
            [{"body": "first", "tag": "a"}, {"body": "second", "tag": "b"}],
            text_key="body",
            default_value="fallback",
        )
        sliced = table.iloc[:1]
        reordered = table.smart_column_order()
        copied = table.copy()
        copied.loc[0, "body"] = "mutated"

        assert sliced.text_key == "body"
        assert sliced.default_value == "fallback"
        assert reordered.text_key == "body"
        assert reordered.default_value == "fallback"
        assert table.loc[0, "body"] == "first"
        assert copied.loc[0, "body"] == "mutated"

    def test_missing_dates_and_numbers_become_json_null(self):
        from lfx.components.processing.converter import TypeConverterComponent

        table = DataFrame(
            [
                {"name": "Alice", "joined": pd.Timestamp("2025-01-01 00:30:00+02:00"), "amount": 2.5},
                {"name": "Bob", "joined": None, "amount": None},
            ]
        )
        original = table.copy()
        result = TypeConverterComponent(input_data=table, output_type="JSON").convert_to_data()

        expected = [
            {"name": "Alice", "joined": "2024-12-31 22:30:00 UTC", "amount": 2.5},
            {"name": "Bob", "joined": None, "amount": None},
        ]
        assert json.loads(str(result)) == {"results": expected}
        assert [json.loads(str(row)) for row in table.to_data_list()] == expected
        pd.testing.assert_frame_equal(table, original)

    def test_missing_cells_in_table_inputs_and_artifacts_are_json_safe(self):
        from lfx.inputs.inputs import TableInput
        from lfx.schema.artifact import ArtifactType, post_process_raw

        frame = pd.DataFrame(
            {
                "amount": [0.0, float("nan")],
                "label": pd.Series(["NaN", float("nan")], dtype=object),
                "payload": [[1, 2], {"ok": False}],
            }
        )
        expected = [
            {"amount": 0.0, "label": "NaN", "payload": [1, 2]},
            {"amount": None, "label": None, "payload": {"ok": False}},
        ]
        processed, _ = post_process_raw(DataFrame(frame), ArtifactType.ARRAY.value)
        for rows in (processed, TableInput(name="records", value=frame).value):
            assert json.loads(json.dumps(rows, allow_nan=False)) == expected

    def test_string_missing_values_and_datetimes_round_trip_cleanly(self, tmp_path):
        """Exercise naive/tz-aware datetimes, fractional seconds, missing strings, and CSV/XLSX round trips."""
        from datetime import datetime, timedelta, timezone

        naive_dt = datetime(2026, 1, 2, 3, 4, 5, 123456)  # noqa: DTZ001
        aware_dt = datetime(2026, 1, 2, 3, 4, 5, 654321, tzinfo=timezone(timedelta(hours=2)))
        table = DataFrame(
            [
                {"text": "alpha", "naive": naive_dt, "aware": aware_dt, "count": 10},
                {"text": None, "naive": None, "aware": None, "count": None},
            ]
        )

        # Missing string cells normalize to None in Data/Document records so JSON stays RFC-8259 valid.
        data_list = table.to_data_list()
        assert data_list[0].data["text"] == "alpha"
        assert data_list[1].data["text"] is None
        assert pd.isna(data_list[1].data["naive"])
        assert pd.isna(data_list[1].data["aware"])
        assert data_list[0].data["naive"] == pd.Timestamp(naive_dt)
        assert data_list[0].data["aware"] == pd.Timestamp(aware_dt)
        # Convert Series explicitly to microseconds rather than assuming integer timestamps are nanoseconds.
        assert table["naive"].dt.as_unit("us").dropna().astype("int64").tolist() == [1_767_323_045_123_456]
        assert table["aware"].dt.tz_convert("UTC").dt.as_unit("us").dropna().astype("int64").tolist() == [
            1_767_315_845_654_321
        ]

        # A single-string-column table with missing values serializes through Data to valid JSON null.
        string_only = DataFrame([{"text": "alpha"}, {"text": None}])
        assert [json.loads(str(item)) for item in string_only.to_data_list()] == [
            {"text": "alpha"},
            {"text": None},
        ]
        assert json.loads(str(string_only.to_data())) == {"results": [{"text": "alpha"}, {"text": None}]}
        docs = string_only.to_lc_documents()
        assert [doc.page_content for doc in docs] == ["alpha", "None"]

        # CSV and XLSX round trips preserve timestamps and row counts.
        export_table = DataFrame(
            [
                {"text": "alpha", "naive": naive_dt, "count": 10},
                {"text": None, "naive": None, "count": 20},
            ]
        )
        csv_path = tmp_path / "roundtrip.csv"
        xlsx_path = tmp_path / "roundtrip.xlsx"
        export_table.to_csv(csv_path, index=False)
        export_table.to_excel(xlsx_path, index=False, engine="openpyxl")

        from_csv = DataFrame(pd.read_csv(csv_path, parse_dates=["naive"]))
        from_xlsx = DataFrame(pd.read_excel(xlsx_path, engine="openpyxl"))
        assert len(from_csv) == 2
        assert from_csv.loc[0, "naive"] == pd.Timestamp(naive_dt)
        assert pd.isna(from_csv.loc[1, "naive"])
        assert pd.isna(from_csv.to_data_list()[1].data["text"])
        assert len(from_xlsx) == 2
        assert from_xlsx.loc[0, "naive"] == pd.Timestamp("2026-01-02 03:04:05.123000")
        assert pd.isna(from_xlsx.to_data_list()[1].data["text"])

    def test_empty_table_with_none_column_label_preserves_none(self):
        empty = DataFrame(columns=[None, "text"])
        assert list(empty.columns) == [None, "text"]

    def test_explicit_columns_iterator_and_explicit_columns_none_preserve_columns(self):
        from_iter = DataFrame([{"a": 1, "b": 2}], columns=iter(["b", "a"]))
        assert list(from_iter.columns) == ["b", "a"]
        assert from_iter.to_dict(orient="records") == [{"b": 2, "a": 1}]

        explicit_none = DataFrame({"text": ["alpha"], None: ["beta"]}, columns=None)
        assert list(explicit_none.columns) == ["text", None]

    def test_table_input_and_artifact_post_process_preserve_none_for_missing_string_cells(self):
        from lfx.inputs.inputs import TableInput
        from lfx.schema.artifact import ArtifactType, post_process_raw

        rows = [{"key": "Header", "value": "token"}, {"key": "Empty", "value": None}]
        table = DataFrame(rows)
        plain_df = pd.DataFrame(rows)

        assert TableInput(name="headers", value=table).value == rows
        assert TableInput(name="headers", value=plain_df).value == rows

        processed, artifact_type = post_process_raw(table, ArtifactType.ARRAY.value)
        assert artifact_type == ArtifactType.ARRAY.value
        assert processed == rows
        assert json.loads(json.dumps(processed, allow_nan=False)) == rows
