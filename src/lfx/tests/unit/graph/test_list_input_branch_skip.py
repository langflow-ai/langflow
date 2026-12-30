"""A router that skips a branch must not take down components another source still feeds.

An If-Else or Smart Router skips everything after the output it did not take. A list input takes
whatever its sources send, so a component that loses one source of a list input keeps running on
the others. A component that loses a single-value input, or every source of a list, stays skipped.
"""

import pytest
from lfx.components.flow_controls.conditional_router import ConditionalRouterComponent
from lfx.components.llm_operations.llm_conditional_router import SmartRouterComponent
from lfx.custom.custom_component.component import Component
from lfx.graph.graph.base import Graph
from lfx.io import HandleInput, MessageTextInput, Output
from lfx.schema.message import Message


class Step(Component):
    """Sends its own id, so a list shows which sources reached it."""

    name = "Step"
    inputs = [MessageTextInput(name="input_value", display_name="Input", required=False)]
    outputs = [Output(display_name="Out", name="out", method="send")]

    def send(self) -> Message:
        return Message(text=self._id)


class Collector(Component):
    name = "Collector"
    inputs = [
        HandleInput(name="items", display_name="Items", input_types=["Message"], is_list=True, required=False),
        MessageTextInput(name="single", display_name="Single", required=False),
    ]
    outputs = [Output(display_name="Out", name="out", method="collect")]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.received: list[str] | None = None

    def collect(self) -> Message:
        self.received = [item.text for item in self.items]
        return Message(text="collected")


class StopsTrue(Component):
    """Stops a branch with ``stop()`` alone, like Guardrails, so no skip is recorded for the run."""

    name = "StopsTrue"
    outputs = [
        Output(display_name="True", name="true_result", method="true_response", group_outputs=True),
        Output(display_name="False", name="false_result", method="false_response", group_outputs=True),
    ]

    def true_response(self) -> Message:
        self.stop("true_result")
        return Message(text="")

    def false_response(self) -> Message:
        return Message(text="passed")


class _SmartRouter(SmartRouterComponent):
    """Smart Router with a fixed category, so no model is called."""

    outputs = [
        Output(display_name="A", name="category_1_result", method="process_case", group_outputs=True),
        Output(display_name="B", name="category_2_result", method="process_case", group_outputs=True),
    ]

    def _get_categorization(self) -> str:
        self._categorization_result = "B"
        return "B"


def _if_else(component_id: str = "router", **settings) -> ConditionalRouterComponent:
    """If-Else that takes the False output."""
    router = ConditionalRouterComponent(_id=component_id)
    router.set(**{"input_text": "routed", "operator": "equals", "match_text": "other", **settings})
    return router


def _smart_router() -> SmartRouterComponent:
    """Smart Router that takes route B."""
    router = _SmartRouter(_id="router")
    router.set(
        input_text="routed",
        routes=[
            {"route_category": "A", "route_description": "a", "output_value": ""},
            {"route_category": "B", "route_description": "b", "output_value": ""},
        ],
    )
    return router


def _graph(components: list[Component], edges: list[tuple[str, str, str, str]]) -> Graph:
    graph = Graph()
    for component in components:
        graph.add_component(component, component._id)
    for source, output, field, target in edges:
        graph.add_component_edge(source, (output, field), target)
    graph.prepare()
    return graph


async def _run(graph: Graph) -> list[str]:
    return [result.vertex.id async for result in graph.async_start() if hasattr(result, "vertex")]


@pytest.mark.parametrize(
    ("router", "skipped_output"),
    [(_if_else, "true_result"), (_smart_router, "category_1_result")],
    ids=["if-else", "smart-router"],
)
async def test_list_input_runs_on_the_sources_a_router_did_not_skip(router, skipped_output):
    collector = Collector(_id="collector")
    graph = _graph(
        [router(), Step(_id="skipped"), Step(_id="other"), collector, Step(_id="after")],
        [
            ("router", skipped_output, "input_value", "skipped"),
            ("skipped", "out", "items", "collector"),
            ("other", "out", "items", "collector"),
            ("collector", "out", "input_value", "after"),
        ],
    )

    built = await _run(graph)

    assert collector.received == ["other"]
    assert "skipped" not in built
    assert built[-2:] == ["collector", "after"]


async def test_list_input_runs_when_the_skipped_source_has_another_input():
    """A model with a system message of its own, as well as the If-Else, is skipped the same way."""
    collector = Collector(_id="collector")
    graph = _graph(
        [_if_else(max_iterations=1), Step(_id="prompt"), Collector(_id="skipped"), Step(_id="other"), collector],
        [
            ("router", "true_result", "single", "skipped"),
            ("prompt", "out", "items", "skipped"),
            ("skipped", "out", "items", "collector"),
            ("other", "out", "items", "collector"),
        ],
    )

    built = await _run(graph)

    assert collector.received == ["other"]
    assert "skipped" not in built


async def test_list_input_stays_skipped_when_every_source_is_skipped():
    collector = Collector(_id="collector")
    graph = _graph(
        [_if_else(), Step(_id="first"), Step(_id="second"), collector],
        [
            ("router", "true_result", "input_value", "first"),
            ("router", "true_result", "input_value", "second"),
            ("first", "out", "items", "collector"),
            ("second", "out", "items", "collector"),
        ],
    )

    assert set(await _run(graph)) == {"router"}
    assert collector.received is None


async def test_list_input_stays_skipped_when_two_routers_skip_its_only_sources():
    collector = Collector(_id="collector")
    graph = _graph(
        [_if_else("router_1"), _if_else("router_2"), Step(_id="first"), Step(_id="second"), collector],
        [
            ("router_1", "true_result", "input_value", "first"),
            ("router_2", "true_result", "input_value", "second"),
            ("first", "out", "items", "collector"),
            ("second", "out", "items", "collector"),
        ],
    )

    assert set(await _run(graph)) == {"router_1", "router_2"}
    assert collector.received is None


def test_list_input_stays_skipped_when_a_skip_from_before_a_resume_took_its_other_source():
    """A resumed run keeps the skipped vertices, but not which router skipped them."""
    graph = _graph(
        [_if_else(), Step(_id="first"), Step(_id="second"), Collector(_id="collector")],
        [
            ("router", "true_result", "input_value", "first"),
            ("first", "out", "items", "collector"),
            ("second", "out", "items", "collector"),
        ],
    )
    graph.conditionally_excluded_vertices = {"second"}

    graph.exclude_branch_conditionally("router", output_name="true_result")

    assert graph.conditionally_excluded_vertices == {"first", "second", "collector"}


def test_list_input_takes_every_source_on_a_graph_restored_from_the_cache():
    """A cached graph doesn't carry what its routers skipped."""
    graph = _graph([Step(_id="source"), Collector(_id="collector")], [("source", "out", "items", "collector")])
    restored = Graph.__new__(Graph)
    restored.__setstate__(graph.__getstate__())

    assert not restored.sends_nothing(restored.get_vertex("source"), "out")


async def test_component_stays_skipped_when_a_single_value_input_is_skipped():
    collector = Collector(_id="collector")
    graph = _graph(
        [_if_else(), Step(_id="other"), collector],
        [("router", "true_result", "single", "collector"), ("other", "out", "items", "collector")],
    )

    assert set(await _run(graph)) == {"other", "router"}
    assert collector.received is None


@pytest.mark.parametrize("max_iterations", [10, 1], ids=["condition", "max-iterations"])
async def test_list_input_leaves_out_the_blank_message_of_an_output_the_router_did_not_take(max_iterations):
    """At Max Iterations the If-Else stops a branch without recording a skip for the run."""
    collector = Collector(_id="collector")
    graph = _graph(
        [_if_else(max_iterations=max_iterations, default_route="false_result"), Step(_id="other"), collector],
        [("router", "true_result", "items", "collector"), ("other", "out", "items", "collector")],
    )

    await _run(graph)

    assert collector.received == ["other"]


async def test_list_input_fed_by_both_outputs_gets_only_the_message_of_the_one_taken():
    collector = Collector(_id="collector")
    graph = _graph(
        [_if_else(), collector],
        [("router", "true_result", "items", "collector"), ("router", "false_result", "items", "collector")],
    )

    await _run(graph)

    assert collector.received == ["routed"]


def test_leaving_a_loop_still_skips_a_list_input_inside_it():
    """The If-Else ends the loop by skipping the way back in, so nothing inside may keep running."""
    graph = _graph(
        [_if_else(), Step(_id="retry"), Step(_id="other"), Collector(_id="collector"), Step(_id="done")],
        [
            ("router", "true_result", "input_value", "retry"),
            ("retry", "out", "items", "collector"),
            ("other", "out", "items", "collector"),
            ("collector", "out", "input_text", "router"),
            ("router", "false_result", "input_value", "done"),
        ],
    )

    graph.exclude_branch_conditionally("router", output_name="true_result")

    assert graph.conditionally_excluded_vertices == {"retry", "collector"}


async def test_list_input_stays_skipped_after_a_component_that_only_stops_its_branch():
    """Guardrails and Human Input keep blocking everything after the output they stop."""
    collector = Collector(_id="collector")
    graph = _graph(
        [StopsTrue(_id="router"), Step(_id="blocked"), Step(_id="other"), collector],
        [
            ("router", "true_result", "input_value", "blocked"),
            ("blocked", "out", "items", "collector"),
            ("other", "out", "items", "collector"),
        ],
    )

    await _run(graph)

    assert collector.received is None


async def test_list_input_fed_by_both_outputs_of_a_component_that_stops_one_runs():
    """Such a component is kept because the other output reaches it, so the stopped source must not break it."""
    collector = Collector(_id="collector")
    graph = _graph(
        [StopsTrue(_id="router"), Step(_id="blocked"), Step(_id="passed"), collector],
        [
            ("router", "true_result", "input_value", "blocked"),
            ("router", "false_result", "input_value", "passed"),
            ("blocked", "out", "items", "collector"),
            ("passed", "out", "items", "collector"),
        ],
    )

    await _run(graph)

    assert collector.received == ["passed"]
