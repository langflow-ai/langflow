import pandas as pd
import pytest
from lfx.components.processing.dataframe_keyword_search import DataFrameKeywordSearch
from lfx.schema.dataframe import DataFrame

from tests.base import DID_NOT_EXIST, ComponentTestBaseWithoutClient


def _search(
    keywords,
    *,
    match_type: str = "any",
    number_candidates: int = 10,
    dataframe: DataFrame | None = None,
    case_sensitive: bool = False,
) -> pd.DataFrame:
    component = DataFrameKeywordSearch()
    component.set_attributes(
        {
            "dataframe": dataframe
            if dataframe is not None
            else DataFrame(
                pd.DataFrame(
                    {
                        "file_path": ["agent.py", "chat_input.py", "openai.py"],
                        "text": ["class Agent: tools", "class ChatInput: message", "class OpenAIModel: tools"],
                    }
                )
            ),
            "column": "text",
            "keywords": keywords,
            "match_type": match_type,
            "case_sensitive": case_sensitive,
            "number_candidates": number_candidates,
        }
    )
    return component.search()


class TestDataFrameKeywordSearch(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        return DataFrameKeywordSearch

    @pytest.fixture
    def default_kwargs(self):
        return {
            "dataframe": DataFrame(pd.DataFrame({"text": pd.Series(["Foo", None], dtype="category")})),
            "column": "text",
            "keywords": ["foo"],
            "match_type": "any",
            "case_sensitive": False,
            "number_candidates": 10,
        }

    @pytest.fixture
    def file_names_mapping(self):
        # The component was introduced after the versions covered by this historical harness.
        return [
            {"version": "1.0.19", "module": "processing", "file_name": DID_NOT_EXIST},
            {"version": "1.1.0", "module": "processing", "file_name": DID_NOT_EXIST},
            {"version": "1.1.1", "module": "processing", "file_name": DID_NOT_EXIST},
        ]

    def test_any_returns_rows_with_at_least_one_keyword(self) -> None:
        assert list(_search(["agent", "openai"])["file_path"]) == ["agent.py", "openai.py"]

    def test_all_returns_rows_with_every_keyword(self) -> None:
        assert list(_search(["class", "tools", "agent"], match_type="all")["file_path"]) == ["agent.py"]

    def test_coverage_ranks_rows_by_the_share_of_keywords_found(self) -> None:
        result = _search(["tools", "openai"], match_type="coverage")
        assert list(result["file_path"]) == ["openai.py", "agent.py"]

    def test_blank_keywords_do_not_match_every_row(self) -> None:
        assert list(_search(["agent", "  "])["file_path"]) == ["agent.py"]

    def test_no_usable_keyword_still_returns_at_most_the_candidate_limit(self) -> None:
        assert len(_search([], number_candidates=2)) == 2

    def test_an_unknown_match_type_is_refused(self) -> None:
        with pytest.raises(ValueError, match="Match Type"):
            _search(["agent"], match_type="or")

    @pytest.mark.parametrize("keywords", [[], ["class"]])
    def test_a_negative_candidate_limit_is_refused(self, keywords: list[str]) -> None:
        with pytest.raises(ValueError, match="Number of Candidates"):
            _search(keywords, number_candidates=-1)

    @pytest.mark.parametrize(
        ("dtype", "values", "keywords"),
        [
            ("category", ["FOO", None, "Foo Bar", "Bar"], ["foo", "bar"]),
            ("Int64", [1, None, 12, 2], ["1", "2"]),
            ("boolean", [True, None, False, True], ["true", "rue"]),
            ("string", ["FOO", None, "Foo Bar", "Bar"], ["foo", "bar"]),
            ("object", ["FOO", None, "Foo Bar", "Bar"], ["foo", "bar"]),
        ],
    )
    @pytest.mark.parametrize("match_type", ["any", "all", "coverage"])
    def test_missing_values_in_search_column(self, dtype, values, keywords, match_type) -> None:
        data = DataFrame(pd.DataFrame({"text": pd.Series(values, dtype=dtype), "row": range(len(values))}))
        original = data.copy(deep=True)
        scores = {
            index: sum(keyword in str(value).lower() for keyword in keywords) / len(keywords)
            for index, value in enumerate(values)
            if value is not None
        }
        expected = [index for index, score in scores.items() if score == 1 or (match_type != "all" and score > 0)]

        result = _search(keywords, dataframe=data, match_type=match_type)
        assert result["text"].dtype == data["text"].dtype
        if match_type == "coverage":
            assert sorted(result["row"]) == expected
            assert list(result["_score"]) == sorted((scores[index] for index in expected), reverse=True)
            assert list(result["_score"]) == [scores[index] for index in result["row"]]
        else:
            assert list(result["row"]) == expected
        pd.testing.assert_frame_equal(data, original)

    @pytest.mark.parametrize("keyword", ["nan", "<NA>", "None"])
    def test_missing_values_do_not_match_string_representations(self, keyword: str) -> None:
        data = DataFrame(pd.DataFrame({"text": pd.Series([None, pd.NA, float("nan"), keyword], dtype="category")}))
        result = _search([keyword], dataframe=data)
        assert list(result["text"]) == [keyword]

    @pytest.mark.parametrize("values", [[1.2, None], [1.2, 2.3]])
    @pytest.mark.parametrize("keyword", ["1.2", "200000047"])
    @pytest.mark.parametrize("match_type", ["any", "all", "coverage"])
    def test_float32_matching_preserves_legacy_text(self, values, keyword, match_type) -> None:
        series = pd.Series(values, dtype="float32")
        data = DataFrame(pd.DataFrame({"text": series, "row": range(len(series))}))
        try:
            legacy_text = series.fillna("").astype(str)
        except TypeError:
            # If pandas rejects legacy conversion, there is no previous string representation to preserve.
            legacy_text = series.astype("string").fillna("")
        expected = [index for index, text in enumerate(legacy_text) if keyword in text]

        result = _search([keyword], dataframe=data, match_type=match_type)

        assert list(result["row"]) == expected
        assert result["text"].dtype == series.dtype

    def test_case_sensitive_search_on_nullable_category(self) -> None:
        data = DataFrame(pd.DataFrame({"text": pd.Series(["Foo", None, "foo"], dtype="category")}))
        assert list(_search(["Foo"], dataframe=data, case_sensitive=True)["text"]) == ["Foo"]

    def test_missing_datetime_is_not_searchable_as_nat(self) -> None:
        data = DataFrame(pd.DataFrame({"text": pd.to_datetime(["2024-01-01", None])}))
        assert _search(["NaT"], dataframe=data).empty
        assert list(_search(["2024-01-01"], dataframe=data)["text"]) == [pd.Timestamp("2024-01-01")]
