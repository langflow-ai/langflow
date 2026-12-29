import pandas as pd
import pytest
from lfx.components.processing.dataframe_keyword_search import DataFrameKeywordSearch
from lfx.schema.dataframe import DataFrame


def _search(
    keywords, *, match_type: str = "any", number_candidates: int = 10, dataframe: DataFrame | None = None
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
            "case_sensitive": False,
            "number_candidates": number_candidates,
        }
    )
    return component.search()


def test_any_returns_rows_with_at_least_one_keyword() -> None:
    assert list(_search(["agent", "openai"])["file_path"]) == ["agent.py", "openai.py"]


def test_all_returns_rows_with_every_keyword() -> None:
    assert list(_search(["class", "tools", "agent"], match_type="all")["file_path"]) == ["agent.py"]


def test_coverage_ranks_rows_by_the_share_of_keywords_found() -> None:
    result = _search(["tools", "openai"], match_type="coverage")
    assert list(result["file_path"]) == ["openai.py", "agent.py"]


def test_blank_keywords_do_not_match_every_row() -> None:
    assert list(_search(["agent", "  "])["file_path"]) == ["agent.py"]


def test_no_usable_keyword_still_returns_at_most_the_candidate_limit() -> None:
    assert len(_search([], number_candidates=2)) == 2


def test_an_unknown_match_type_is_refused() -> None:
    with pytest.raises(ValueError, match="Match Type"):
        _search(["agent"], match_type="or")


@pytest.mark.parametrize("keywords", [[], ["class"]])
def test_a_negative_candidate_limit_is_refused(keywords: list[str]) -> None:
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
def test_missing_values_in_search_column(dtype, values, keywords, match_type) -> None:
    data = DataFrame(pd.DataFrame({"text": pd.Series(values, dtype=dtype), "row": range(len(values))}))
    original = data.copy(deep=True)
    scores = {
        index: sum(keyword in str(value).lower() for keyword in keywords) / len(keywords)
        for index, value in enumerate(values)
        if value is not None
    }
    expected = [index for index, score in scores.items() if score == 1 or (match_type != "all" and score > 0)]
    if match_type == "coverage":
        expected.sort(key=scores.get, reverse=True)

    result = _search(keywords, dataframe=data, match_type=match_type)
    assert list(result["row"]) == expected
    assert result["text"].dtype == data["text"].dtype
    if match_type == "coverage":
        assert list(result["_score"]) == [scores[index] for index in expected]
    pd.testing.assert_frame_equal(data, original)


@pytest.mark.parametrize("keyword", ["nan", "<NA>", "None"])
def test_missing_values_do_not_match_string_representations(keyword: str) -> None:
    data = DataFrame(pd.DataFrame({"text": pd.Series([None, pd.NA, float("nan"), keyword], dtype="category")}))
    result = _search([keyword], dataframe=data)
    assert list(result["text"]) == [keyword]
