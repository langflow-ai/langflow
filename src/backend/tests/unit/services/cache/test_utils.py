from copy import deepcopy

from langflow.services.cache.utils import filter_json


def test_filter_json_drops_canvas_fields_from_a_copy():
    node = {"id": "Agent-1", "data": {"type": "Agent"}}
    canvas = {"position": {"x": 1, "y": 2}, "positionAbsolute": {"x": 1, "y": 2}, "selected": True, "dragging": False}
    flow = {"nodes": [{**node, **canvas}], "viewport": {"zoom": 1}, "chatHistory": ["hello"]}
    original = deepcopy(flow)

    assert filter_json(flow) == {"nodes": [node]}
    assert flow == original
