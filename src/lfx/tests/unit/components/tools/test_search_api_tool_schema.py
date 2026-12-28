from pathlib import Path

import pytest
from lfx.components.tools import search_api
from lfx.custom.eval import eval_custom_component_code
from pydantic import ValidationError

SOURCE = Path(search_api.__file__).read_text(encoding="utf-8")


def _build_tool_from_source():
    component = eval_custom_component_code(SOURCE)(_code=SOURCE)
    component.api_key = "fake-key"
    component.engine = "google"
    return component.build_tool()


def test_should_validate_tool_arguments_when_component_is_loaded_from_its_code():
    tool = _build_tool_from_source()

    args = tool.args_schema.model_validate({"query": "langflow", "params": {"gl": "us"}})

    assert args.query == "langflow"
    assert args.params == {"gl": "us"}
    assert args.max_results == 5


def test_should_reject_malformed_tool_arguments_when_component_is_loaded_from_its_code():
    tool = _build_tool_from_source()

    with pytest.raises(ValidationError):
        tool.args_schema.model_validate({"query": "langflow", "params": "not-a-dict"})
