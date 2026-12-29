"""Missing text cells must read the same whether pandas infers object (2.x) or string (3.x) columns."""

import datetime
import json
from types import SimpleNamespace

import pandas as pd
import pytest
from langchain_core.tools import StructuredTool
from lfx.base.data.base_file import _read_structured_rows
from lfx.base.tools.component_tool import ComponentToolkit
from lfx.components.files_and_knowledge.save_file import SaveToFileComponent
from lfx.components.llm_operations.batch_run import BatchRunComponent
from lfx.components.llm_operations.lambda_filter import LambdaFilterComponent
from lfx.components.processing.dataframe_operations import DataFrameOperationsComponent
from lfx.components.processing.operations import OperationsComponent
from lfx.components.processing.parse_dataframe import ParseDataFrameComponent
from lfx.components.processing.parser import ParserComponent
from lfx.custom.custom_component.component import Component
from lfx.helpers.data import safe_convert
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame


@pytest.fixture(params=[False, True], ids=["object_strings", "inferred_strings"], autouse=True)
def infer_string(request):
    """Run each test with the pandas 2 and the pandas 3 string inference."""
    with pd.option_context("future.infer_string", request.param):
        yield request.param


@pytest.fixture
def table(infer_string):
    frame = DataFrame([{"name": "Ann", "note": "vip"}, {"name": "Bob", "note": None}])
    assert isinstance(frame["note"].dtype, pd.StringDtype) is infer_string
    return frame


def test_restore_missing_strings_keeps_input_and_other_columns():
    from lfx.schema.dataframe import restore_missing_strings

    frame = DataFrame(
        {"note": ["a", None], "score": [1.5, None], "full": ["x", "y"], "when": pd.to_datetime(["2026-01-02", None])}
    )
    dtypes = frame.dtypes.copy()

    restored = restore_missing_strings(frame)

    assert restored["note"].tolist() == ["a", None]
    assert restored[["score", "full", "when"]].dtypes.equals(dtypes[["score", "full", "when"]])
    assert frame.dtypes.equals(dtypes)


def test_restore_missing_strings_handles_duplicate_column_names():
    from lfx.schema.dataframe import restore_missing_strings

    frame = DataFrame(pd.DataFrame([["a", None], [None, "b"]], columns=["note", "note"]))

    assert restore_missing_strings(frame).to_numpy().tolist() == [["a", None], [None, "b"]]


def test_records_keep_none_for_nullable_string_column():
    from lfx.schema.dataframe import dataframe_to_records

    frame = DataFrame({"note": pd.Series(["a", None], dtype="string")})

    assert dataframe_to_records(frame) == [{"note": "a"}, {"note": None}]


def test_restore_missing_strings_returns_complete_frame_unchanged():
    from lfx.schema.dataframe import restore_missing_strings

    frame = DataFrame({"note": ["a", "b"]})

    assert restore_missing_strings(frame) is frame


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        (lambda: pd.Series(["a", None]), ["a", "None"]),
        (lambda: pd.Series([1.5, None]), ["1.5", "nan"]),
        (lambda: pd.Series(pd.to_datetime(["2026-01-02", None])), ["2026-01-02", "NaT"]),
        (lambda: pd.Series([1, None], dtype="Int64"), ["1", "<NA>"]),
        (lambda: pd.Series([True, None], dtype=object), ["True", "None"]),
    ],
    ids=["text", "float", "datetime", "nullable_int", "object"],
)
def test_column_to_text_converts_missing_cells(column, expected):
    from lfx.schema.dataframe import column_to_text

    text = column_to_text(column())

    assert text.tolist() == expected


@pytest.mark.parametrize("clean_data", [False, True])
def test_safe_convert_leaves_missing_text_blank(table, clean_data):
    markdown = safe_convert(table, clean_data=clean_data)

    assert "nan" not in markdown
    assert "Bob" in markdown


def test_to_message_leaves_missing_text_blank(table):
    markdown = table.to_message().text

    assert "nan" not in markdown
    assert "Bob" in markdown


@pytest.mark.parametrize("as_data", [False, True], ids=["table", "data"])
def test_save_markdown_leaves_missing_text_blank(table, as_data, tmp_path):
    path = tmp_path / "out.md"
    component = SaveToFileComponent()
    if as_data:
        component._save_data(Data(data={"name": ["Ann", "Bob"], "note": ["vip", None]}), path, "markdown")
    else:
        component._save_dataframe(table, path, "markdown")

    content = path.read_text(encoding="utf-8")
    assert "nan" not in content
    assert "Bob" in content


def test_parsers_format_missing_text_as_none(table):
    parsed = ParserComponent(input_data=table, pattern="{name}:{note}", sep="|", mode="Parser").parse_combined_text()
    legacy = ParseDataFrameComponent(df=table, template="{name}:{note}", sep="|").parse_data()

    assert parsed.text == "Ann:vip|Bob:None"
    assert legacy.text == "Ann:vip|Bob:None"


def test_parse_dataframe_keeps_duration_and_mixed_row_formatting():
    durations = DataFrame({"duration": pd.Series([datetime.timedelta(days=2)], dtype=object)})
    mixed = DataFrame({"name": ["Ann", "Bob"], "note": ["vip", None], "score": [0.5, None]})

    assert ParseDataFrameComponent(df=durations, template="{duration}", sep="|").parse_data().text == "2 days 00:00:00"
    assert ParseDataFrameComponent(df=mixed, template="{name}:{note}:{score}", sep="|").parse_data().text == (
        "Ann:vip:0.5|Bob:None:nan"
    )


def test_parse_dataframe_keeps_numeric_and_datetime_formatting():
    frame = DataFrame({"when": pd.to_datetime(["2026-01-02 03:04:05.678901", None])})
    numbers = DataFrame({"count": [1, 2], "score": [0.5, 1.0]})

    assert ParseDataFrameComponent(df=frame, template="{when}", sep="|").parse_data().text == (
        "2026-01-02 03:04:05.678901|NaT"
    )
    assert ParseDataFrameComponent(df=numbers, template="{count}/{score}", sep="|").parse_data().text == (
        "1.0/0.5|2.0/1.0"
    )


@pytest.mark.parametrize("component_class", [OperationsComponent, DataFrameOperationsComponent])
@pytest.mark.parametrize(
    ("operator", "value", "expected"),
    [
        ("contains", "None", ["Bob"]),
        ("not contains", "vip", ["Bob"]),
        ("not contains", "None", ["Ann"]),
        ("starts with", "No", ["Bob"]),
        ("ends with", "ne", ["Bob"]),
        ("less than", "b", ["Bob"]),
        ("greater than", "a", ["Ann"]),
    ],
)
def test_filter_text_operators_match_missing_cells(table, component_class, operator, value, expected):
    component = component_class()
    component.set(df=table, column_name="note", filter_operator=operator, filter_value=value)

    assert component.filter_rows_by_value(table)["name"].tolist() == expected


class _EchoModel:
    def __init__(self):
        self.prompts = []

    def with_config(self, _config):
        return self

    async def abatch(self, conversations, **_kwargs):
        self.prompts.extend(conversation[-1]["content"] for conversation in conversations)
        return [SimpleNamespace(content="ok") for _ in conversations]


@pytest.mark.parametrize("column_name", ["note", ""], ids=["column", "toml"])
async def test_batch_run_sends_missing_text_as_string(table, column_name):
    model = _EchoModel()
    component = BatchRunComponent()
    component.set(model=model, df=table, column_name=column_name, enable_metadata=True)

    result = await component.run_batch()

    assert all(isinstance(prompt, str) for prompt in model.prompts)
    assert "None" in model.prompts[1]
    assert "nan" not in model.prompts[1]
    assert result.to_data_list()[1].data["note"] is None


@pytest.mark.parametrize("as_list", [False, True], ids=["table", "list"])
def test_lambda_filter_input_is_valid_json(table, as_list):
    component = LambdaFilterComponent()
    component.set(data=[table] if as_list else table)

    encoded = json.dumps(component._extract_structured_data(), allow_nan=False)

    assert json.loads(encoded)[1] == {"name": "Bob", "note": None}


def test_parquet_rows_keep_none_for_missing_text(table, tmp_path):
    path = tmp_path / "rows.parquet"
    table.to_parquet(path, index=False)

    assert _read_structured_rows(path, ".parquet") == [{"name": "Ann", "note": "vip"}, {"name": "Bob", "note": None}]


def test_tool_metadata_without_commands_keeps_description():
    def lookup(query: str) -> str:
        return query

    tools = [
        StructuredTool.from_function(lookup, name=name, description=f"{name} tool", tags=[name])
        for name in ("first", "second")
    ]
    metadata = pd.DataFrame(
        [
            {"name": "first", "description": "first tool", "tags": ["first"], "commands": "/first"},
            {"name": "second", "description": "second tool", "tags": ["second"], "commands": None},
        ]
    )

    updated = ComponentToolkit(component=Component(), metadata=metadata).update_tools_metadata(tools)

    assert updated[1].description == "second tool"
