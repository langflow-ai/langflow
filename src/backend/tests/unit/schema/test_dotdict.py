import copy

import pytest
from langflow.schema.dotdict import dotdict


def test_langflow_dotdict_deepcopy_and_underscore_attributes():
    """Verify the langflow.schema.dotdict copy matches lfx.schema.dotdict protocol handling."""
    sample = dotdict({"name": "test", "nested": {"key": "value"}, "_input_type": "MultilineInput"})

    assert hasattr(sample, "__deepcopy__") is False
    assert getattr(sample, "__deepcopy__", None) is None
    with pytest.raises(AttributeError):
        _ = sample.__deepcopy__
    with pytest.raises(AttributeError):
        _ = sample._missing

    copied = copy.deepcopy(sample)
    assert copied == sample
    assert copied is not sample
    assert copied["nested"] is not sample["nested"]

    assert sample._input_type == "MultilineInput"
    assert sample.missing == {}
    assert sample.missing.deeper == {}
