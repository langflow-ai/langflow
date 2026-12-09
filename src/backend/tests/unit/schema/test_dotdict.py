import copy

from langflow.schema.dotdict import dotdict


def test_dotdict_deepcopy_returns_independent_copy():
    """Deep copying a dotdict must not call the empty dotdict returned for a missing __deepcopy__."""
    dd = dotdict({"a": 1, "nested": {"b": [1, 2]}})
    assert not hasattr(dd, "__deepcopy__")

    copied = copy.deepcopy(dd)
    assert isinstance(copied, dotdict)
    assert copied == dd
    copied.nested.b.append(3)
    assert dd.nested.b == [1, 2]

    # Plain missing keys still return an empty dotdict.
    assert dd.missing == dotdict()
