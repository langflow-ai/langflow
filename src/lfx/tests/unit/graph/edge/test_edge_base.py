import copy
import pickle
import re
import sys
from pathlib import Path

import pytest
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph.edge.base import CycleEdge, Edge
from lfx.graph.edge.field_mapping import FieldMapping
from lfx.graph.graph.base import Graph

sys.path.insert(0, str(Path(__file__).parent))
from _field_mapping_components import RECORDED_FIELDS, connect, connect_loop_feedback, mapped_graph, mapping


@pytest.mark.skip("Temporarilty disabled")
def test_edge_raises_error_on_invalid_target_handle():
    from lfx.components.processing import PromptComponent
    from lfx_openai.components.openai.openai_chat_model import OpenAIModelComponent

    template = """Answer the user as if you were a pirate.

User: {user_input}

Answer:
"""
    chat_input = ChatInput()
    prompt_component = PromptComponent()
    prompt_component.set(
        template=template,
        user_input=chat_input.message_response,
    )

    openai_component = OpenAIModelComponent()
    openai_component.set(input_values=prompt_component.build_prompt)

    chat_output = ChatOutput()
    chat_output.set(input_value=openai_component.text_response)
    with pytest.raises(
        ValueError, match=re.escape("Component OpenAI field 'input_values' might not be a valid input.")
    ):
        Graph(start=chat_input, end=chat_output)


# --- Field mappings ---------------------------------------------------------------------------


def _edge_data(output_name: str, input_name: str, field_mapping: dict | None) -> tuple[Graph, dict]:
    graph = mapped_graph({}, [], prepare=False)
    edge = connect(graph, "source", output_name, "recorder", input_name, field_mapping)
    return graph, copy.deepcopy(edge)


def _build(output_name: str, input_name: str, field_mapping: dict | None, edge_class=Edge) -> Edge:
    graph, edge = _edge_data(output_name, input_name, field_mapping)
    return edge_class(graph.get_vertex("source"), graph.get_vertex("recorder"), edge)


class TestMappedEdgeValidation:
    def test_json_output_into_a_text_field_is_valid_with_a_mapping(self):
        edge = _build("event_data", "text", mapping("payload", "data", "from"))

        assert edge.valid_handles
        assert edge.field_mapping == FieldMapping(path=("payload", "data", "from"))
        assert edge.matched_type == "JSON"
        assert edge.target_param == "text"

    def test_the_same_edge_without_a_mapping_is_still_refused(self):
        graph, edge = _edge_data("event_data", "message_text", None)

        with pytest.raises(ValueError, match="has invalid handles"):
            Edge(graph.get_vertex("source"), graph.get_vertex("recorder"), edge)

    @pytest.mark.parametrize("input_name", RECORDED_FIELDS)
    def test_every_mappable_kind_accepts_json(self, input_name):
        assert _build("event_data", input_name, mapping("payload")).field_mapping is not None

    def test_table_output_is_a_structured_source(self):
        assert _build("rows", "text", mapping(0, "id")).matched_type == "Table"

    @pytest.mark.parametrize("drop", [True, False], ids=["absent", "null"])
    def test_canvas_handle_without_input_types_is_accepted(self, drop):
        graph, edge = _edge_data("event_data", "count", mapping("payload", "count"))
        if drop:
            edge["data"]["targetHandle"].pop("inputTypes")
        else:
            edge["data"]["targetHandle"]["inputTypes"] = None

        built = Edge(graph.get_vertex("source"), graph.get_vertex("recorder"), edge)

        assert built.target_handle.input_types == []
        assert built.valid_handles

    def test_null_input_types_without_a_mapping_still_fails(self):
        graph, edge = _edge_data("event_data", "count", None)
        edge["data"]["targetHandle"]["inputTypes"] = None

        with pytest.raises(ValueError, match="might not be a valid input"):
            Edge(graph.get_vertex("source"), graph.get_vertex("recorder"), edge)

    def test_message_output_has_no_fields_to_map(self):
        with pytest.raises(ValueError, match=re.escape("its Summary output is not JSON or a Table")) as excinfo:
            _build("summary", "text", mapping("text"))

        assert str(excinfo.value).startswith("Cannot map a field from Event Source into Text on Recorder:")

    @pytest.mark.parametrize(
        ("input_name", "reason"),
        [
            ("secret", "it is a secret field"),
            ("choice", "it is a dropdown"),
            ("many", "it takes a list of values"),
            ("tuning", "it is an advanced setting"),
        ],
    )
    def test_unmappable_targets_are_refused_with_the_reason(self, input_name, reason):
        with pytest.raises(ValueError, match=re.escape(reason)):
            _build("event_data", input_name, mapping("payload"))

    def test_tool_mode_node_refuses_its_tool_fields(self):
        graph, edge = _edge_data("event_data", "text", mapping("payload"))
        recorder = graph.get_vertex("recorder")
        recorder.data["node"]["tool_mode"] = True
        recorder.data["node"]["template"]["text"]["tool_mode"] = True

        with pytest.raises(ValueError, match="the component is in tool mode"):
            Edge(graph.get_vertex("source"), recorder, edge)

    def test_malformed_mapping_names_both_ends(self):
        with pytest.raises(ValueError, match=re.escape("into Count on Recorder is not valid: path is empty")):
            _build("event_data", "count", {"version": 1, "path": []})

    def test_newer_mapping_version_asks_for_an_update(self):
        with pytest.raises(ValueError, match="Update Langflow to run this flow"):
            _build("event_data", "count", {"version": 2, "path": ["a"]})

    def test_legacy_base_class_handles_refuse_mappings(self):
        graph, edge = _edge_data("event_data", "data", mapping("payload"))
        edge["data"]["sourceHandle"]["baseClasses"] = ["Data"]

        with pytest.raises(ValueError, match="the connection uses a legacy format"):
            Edge(graph.get_vertex("source"), graph.get_vertex("recorder"), edge)

    def test_legacy_component_source_refuses_mappings(self):
        """Only a ComponentVertex reads results per edge, which is where the mapping is applied."""
        graph, edge = _edge_data("event_data", "text", mapping("payload"))
        graph.get_vertex("source").data["node"]["template"]["_type"] = "CustomComponent"

        with pytest.raises(ValueError, match="Event Source is a legacy component"):
            Edge(graph.get_vertex("source"), graph.get_vertex("recorder"), edge)

    def test_cycle_edges_keep_their_mapping(self):
        """An edge into or out of a component in a loop still reads its value through the mapping."""
        edge = _build("event_data", "count", mapping("payload", "count"), edge_class=CycleEdge)

        assert edge.is_cycle
        assert edge.field_mapping == FieldMapping(path=("payload", "count"))

    def test_cycle_edges_without_a_mapping_are_unchanged(self):
        assert _build("event_data", "data", None, edge_class=CycleEdge).is_cycle

    @staticmethod
    def _loop_graph() -> Graph:
        graph = mapped_graph({}, [], prepare=False)
        graph.add_component(LoopComponent(_id="loop"), "loop")
        return graph

    def test_loop_item_output_refuses_mappings(self):
        graph = self._loop_graph()
        edge = connect(graph, "loop", "item", "recorder", "data", mapping("text"))

        with pytest.raises(ValueError, match="feeds a loop body") as excinfo:
            Edge(graph.get_vertex("loop"), graph.get_vertex("recorder"), edge)

        assert str(excinfo.value) == (
            "Cannot map a field from Loop into Data on Recorder: the Item output feeds a loop body, "
            "which receives each item directly, so a mapping there would be skipped."
        )

    def test_loop_feedback_refuses_mappings(self):
        graph = self._loop_graph()
        edge = connect_loop_feedback(graph, "source", "event_data", "loop")
        edge["data"]["fieldMapping"] = mapping("payload")

        with pytest.raises(ValueError, match="feeds a result back into a loop, which collects it directly"):
            CycleEdge(graph.get_vertex("source"), graph.get_vertex("loop"), edge)

    def test_other_loop_outputs_accept_mappings(self):
        graph = self._loop_graph()
        edge = connect(graph, "loop", "done", "recorder", "text", mapping(0, "text"))

        assert Edge(graph.get_vertex("loop"), graph.get_vertex("recorder"), edge).field_mapping is not None


class TestMappedEdgeIdentity:
    def test_mapping_is_part_of_equality_and_hash(self):
        first = _build("event_data", "text", mapping("payload", "a"))
        same = _build("event_data", "text", mapping("payload", "a"))
        other = _build("event_data", "text", mapping("payload", "b"))

        assert first == same
        assert hash(first) == hash(same)
        assert first != other
        assert hash(first) != hash(other)

    def test_repr_shows_the_path(self):
        assert repr(_build("event_data", "text", mapping("payload", "items", 0))) == (
            "source -[event_data:payload.items[0]->text]-> recorder"
        )

    def test_unmapped_repr_is_unchanged(self):
        assert repr(_build("event_data", "data", None)) == "source -[event_data->data]-> recorder"

    def test_pickling_keeps_the_mapping(self):
        edge = _build("event_data", "count", mapping("payload", "count", on_missing="default"))

        restored = pickle.loads(pickle.dumps(edge))  # noqa: S301

        assert restored.field_mapping == edge.field_mapping
        assert restored == edge

    def test_edge_pickled_before_mappings_existed_has_none(self):
        edge = _build("event_data", "data", None)
        state = dict(edge.__dict__)
        state.pop("field_mapping")
        restored = Edge.__new__(Edge)

        restored.__setstate__(state)

        assert restored.field_mapping is None

    def test_to_data_keeps_the_stored_mapping(self):
        raw = mapping("payload", "first name")

        assert _build("event_data", "text", raw).to_data()["data"]["fieldMapping"] == raw

    def test_graph_dedupes_identical_mapped_edges_but_keeps_distinct_ones(self):
        graph = mapped_graph(
            {},
            [
                ("event_data", "text", mapping("payload", "a")),
                ("event_data", "count", mapping("payload", "b")),
            ],
            prepare=False,
        )
        graph._edges.append(copy.deepcopy(graph._edges[0]))

        graph.prepare()

        assert sorted(repr(edge) for edge in graph.edges) == [
            "source -[event_data:payload.a->text]-> recorder",
            "source -[event_data:payload.b->count]-> recorder",
        ]

    def test_pickled_graph_keeps_edge_mappings(self):
        graph = mapped_graph({}, [("event_data", "count", mapping("payload", "count"))])

        restored = pickle.loads(pickle.dumps(graph))  # noqa: S301

        assert [edge.field_mapping for edge in restored.edges] == [FieldMapping(path=("payload", "count"))]
