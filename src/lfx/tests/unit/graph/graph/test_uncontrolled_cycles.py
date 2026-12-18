"""A cycle through regular ports runs only when a Loop or an If-Else controls it.

The editor refuses to draw such a cycle, but an import or the API can still send one. Without a
Loop or an If-Else in it, the engine either reported success for nodes that never built or kept
building until the server restarted.
"""

from __future__ import annotations

import asyncio
from collections import Counter

import pytest
from lfx.components.flow_controls.conditional_router import ConditionalRouterComponent
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.input_output import TextOutputComponent
from lfx.components.input_output.text import TextInputComponent
from lfx.components.processing.create_list import CreateListComponent
from lfx.components.processing.message_to_data import MessageToDataComponent
from lfx.components.processing.parser import ParserComponent
from lfx.custom.custom_component.component import Component
from lfx.graph.graph.base import Graph
from lfx.io import HandleInput, MessageTextInput, Output
from lfx.schema.message import Message


class Echo(Component):
    display_name = "Echo"
    name = "Echo"
    inputs = [
        MessageTextInput(name="incoming", display_name="Incoming"),
        MessageTextInput(name="loopback", display_name="Loopback"),
    ]
    outputs = [Output(display_name="Out", name="out", method="echo")]

    def echo(self) -> Message:
        return Message(text=f"{self.incoming or ''}{self.loopback or ''}")


class Join(Component):
    display_name = "Join"
    name = "Join"
    inputs = [
        MessageTextInput(name="first", display_name="First"),
        MessageTextInput(name="second", display_name="Second"),
        MessageTextInput(name="third", display_name="Third"),
    ]
    outputs = [Output(display_name="Out", name="out", method="join")]

    def join(self) -> Message:
        return Message(text="".join(str(v or "") for v in (self.first, self.second, self.third)))


class Done(Component):
    display_name = "Done"
    name = "Done"
    inputs = [HandleInput(name="value", display_name="Value", input_types=["DataFrame", "Data"])]
    outputs = [Output(display_name="Out", name="out", method="take")]

    def take(self) -> Message:
        return Message(text="done")


def _flow(*components: Component) -> Graph:
    """The JSON flow the server loads, straight from the components and the edges they were set with."""
    nodes = [component.to_frontend_node() for component in components]
    edges = [edge for component in components for edge in component.get_edges()]
    return Graph.from_payload({"nodes": nodes, "edges": edges})


async def _run(graph: Graph, *, timeout: float = 20) -> Counter:
    builds: Counter = Counter()

    async def drive() -> None:
        async for result in graph.async_start(config={"output": {"cache": False}}):
            if hasattr(result, "vertex"):
                builds[result.vertex.id] += 1

    await asyncio.wait_for(drive(), timeout=timeout)
    return builds


def test_a_rooted_cycle_through_regular_ports_is_refused_before_anything_builds():
    root = TextInputComponent(_id="root", input_value="in")
    alpha = Echo(_id="alpha")
    beta = Echo(_id="beta")
    sink = TextOutputComponent(_id="sink")
    alpha.set(incoming=root.text_response, loopback=beta.echo)
    beta.set(incoming=alpha.echo)
    sink.set(input_value=beta.echo)
    graph = _flow(root, alpha, beta, sink)

    with pytest.raises(ValueError, match="cycle that no Loop or If-Else controls") as refused:
        graph.prepare()

    assert "alpha" in str(refused.value)
    assert "beta" in str(refused.value)
    assert "root" not in str(refused.value)
    assert not graph.run_manager.ran_at_least_once


@pytest.mark.parametrize("first_id", ["ChatB", "cee"])
def test_a_rootless_cycle_is_refused_whatever_its_ids(first_id):
    # An id holding "chat" made the engine start the cycle and build forever; any other id dropped it silently.
    first = Echo(_id=first_id)
    second = Echo(_id="second")
    sink = TextOutputComponent(_id="sink")
    first.set(incoming=second.echo)
    second.set(incoming=first.echo)
    sink.set(input_value=second.echo)

    with pytest.raises(ValueError, match="cycle"):
        _flow(first, second, sink).prepare()


def test_a_component_wired_into_itself_is_refused():
    root = TextInputComponent(_id="root", input_value="in")
    echo = Echo(_id="echo")
    echo.set(incoming=root.text_response, loopback=echo.echo)
    sink = TextOutputComponent(_id="sink")
    sink.set(input_value=echo.echo)

    with pytest.raises(ValueError, match="cycle"):
        _flow(root, echo, sink).prepare()


def test_a_cycle_sharing_a_node_with_an_if_else_loop_is_still_refused():
    root = TextInputComponent(_id="root", input_value="in")
    alpha = Echo(_id="alpha")
    beta = Echo(_id="beta")
    router = ConditionalRouterComponent(_id="if_else").set(
        input_text=alpha.echo, match_text="never matches", operator="equals"
    )
    alpha.set(incoming=root.text_response, loopback=beta.echo)
    beta.set(incoming=alpha.echo, loopback=router.false_response)
    sink = TextOutputComponent(_id="sink")
    sink.set(input_value=router.true_response)

    with pytest.raises(ValueError, match="cycle") as refused:
        _flow(root, alpha, beta, router, sink).prepare()

    assert "if_else" not in str(refused.value)


def test_an_if_else_beside_the_cycle_does_not_make_it_controlled():
    root = TextInputComponent(_id="root", input_value="in")
    router = ConditionalRouterComponent(_id="if_else").set(
        input_text=root.text_response, match_text="never matches", operator="equals"
    )
    alpha = Echo(_id="alpha")
    beta = Echo(_id="beta")
    alpha.set(incoming=router.true_response, loopback=beta.echo)
    beta.set(incoming=alpha.echo)
    sink = TextOutputComponent(_id="sink")
    sink.set(input_value=beta.echo)

    with pytest.raises(ValueError, match="cycle"):
        _flow(root, router, alpha, beta, sink).prepare()


def test_an_if_else_whose_routes_both_lead_back_into_the_cycle_is_refused():
    root = TextInputComponent(_id="root", input_value="in")
    join = Join(_id="join")
    router = ConditionalRouterComponent(_id="if_else").set(
        input_text=join.join, match_text="never matches", operator="equals"
    )
    # At Max Iterations the If-Else only swaps which route it stops, so with no route out it never leaves.
    join.set(first=root.text_response, second=router.true_response, third=router.false_response)

    with pytest.raises(ValueError, match="cycle") as refused:
        _flow(root, join, router).prepare()

    assert "(if_else)" in str(refused.value)


def test_an_if_else_route_that_also_leads_back_into_the_cycle_is_not_a_way_out():
    root = TextInputComponent(_id="root", input_value="in")
    join = Join(_id="join")
    router = ConditionalRouterComponent(_id="if_else").set(
        input_text=join.join, match_text="never matches", operator="equals"
    )
    join.set(first=root.text_response, second=router.true_response, third=router.false_response)
    # true_result also reaches a node outside the cycle, but taking it still re-enters the cycle.
    outside = TextOutputComponent(_id="outside")
    outside.set(input_value=router.true_response)

    with pytest.raises(ValueError, match="cycle") as refused:
        _flow(root, join, router, outside).prepare()

    assert "(if_else)" in str(refused.value)


def _nested_if_elses() -> tuple[TextInputComponent, Join, ConditionalRouterComponent, ConditionalRouterComponent]:
    """An outer If-Else loop that enters an inner one; each If-Else's false route goes round again."""
    outer_in = TextInputComponent(_id="outer_in", input_value="in")
    inner_in = Join(_id="inner_in")
    outer = ConditionalRouterComponent(_id="outer_if").set(
        input_text=outer_in.text_response, match_text="never matches", operator="equals"
    )
    inner = ConditionalRouterComponent(_id="inner_if").set(
        input_text=inner_in.join, match_text="never matches", operator="equals"
    )
    return outer_in, inner_in, outer, inner


def test_an_if_else_loop_nested_in_another_is_not_refused():
    outer_in, inner_in, outer, inner = _nested_if_elses()
    inner_in.set(first=outer.false_response, second=inner.false_response)
    # The inner loop's way out feeds the outer loop; the outer loop's way out is the sink.
    outer_in.set(input_value=inner.true_response)
    sink = TextOutputComponent(_id="sink")
    sink.set(input_value=outer.true_response)

    _flow(outer_in, inner_in, outer, inner, sink).prepare()


def test_a_nested_if_else_with_no_route_out_of_its_own_loop_is_still_refused():
    outer_in, inner_in, outer, inner = _nested_if_elses()
    # Both inner routes go round the inner loop; only the Join leads back to the outer one.
    inner_in.set(first=outer.false_response, second=inner.true_response, third=inner.false_response)
    outer_in.set(input_value=inner_in.join)
    sink = TextOutputComponent(_id="sink")
    sink.set(input_value=outer.true_response)

    with pytest.raises(ValueError, match="cycle") as refused:
        _flow(outer_in, inner_in, outer, inner, sink).prepare()

    assert "(inner_if)" in str(refused.value)
    assert "outer_if" not in str(refused.value)


async def test_an_if_else_whose_exit_route_is_left_unconnected_still_runs():
    text_input = TextInputComponent(_id="text_in", input_value="in")
    router = ConditionalRouterComponent(_id="if_else").set(
        input_text=text_input.text_response,
        match_text="never matches",
        operator="equals",
        max_iterations=3,
        default_route="true_result",
    )
    text_input.set(input_value=router.false_response)
    # Taking true_result ends the run: an unconnected route leaves the cycle.
    shown = TextOutputComponent(_id="shown")
    shown.set(input_value=text_input.text_response)

    # A start component, so the engine always enters the cycle; without one it picks a start by hash order.
    builds = await _run(Graph(text_input, shown))

    assert builds["if_else"] == 3


def test_a_partial_run_of_a_flow_with_an_uncontrolled_cycle_is_refused_too():
    text_input = TextInputComponent(_id="text_in", input_value="hi")
    text_output = TextOutputComponent(_id="text_out")
    text_output.set(input_value=text_input.text_response)
    alpha = Echo(_id="alpha")
    beta = Echo(_id="beta")
    alpha.set(incoming=beta.echo)
    beta.set(incoming=alpha.echo)
    graph = _flow(text_input, text_output, alpha, beta)

    with pytest.raises(ValueError, match="cycle"):
        graph.prepare(stop_component_id="text_out")


async def test_an_if_else_loop_still_runs_and_leaves_on_its_default_route():
    text_input = TextInputComponent(_id="text_input")
    router = ConditionalRouterComponent(_id="router").set(
        input_text=text_input.text_response,
        match_text="never matches",
        operator="equals",
        true_case_message="done",
        false_case_message="again",
        max_iterations=3,
        default_route="true_result",
    )
    text_input.set(input_value=router.false_response)
    text_output = TextOutputComponent(_id="text_output")
    text_output.set(input_value=router.true_response)

    builds = await _run(Graph(text_input, text_output))

    assert builds == {"text_input": 3, "router": 3, "text_output": 1}


async def test_a_loop_feeding_its_items_back_still_runs():
    items = CreateListComponent(_id="items", texts=["a", "b", "c"])
    loop = LoopComponent(_id="loop")
    loop.set(data=items.create_list)
    parse = ParserComponent(_id="parse", mode="Stringify")
    parse.set(input_data=loop.item_output)
    to_data = MessageToDataComponent(_id="to_data")
    to_data.set(message=parse.parse_combined_text)
    loop.set(item=to_data.convert_message_to_data)
    done = Done(_id="done")
    done.set(value=loop.done_output)

    builds = await _run(Graph(items, done))

    assert builds["done"] == 1


def test_an_uncontrolled_cycle_inside_a_loop_body_is_refused():
    items = CreateListComponent(_id="items", texts=["a", "b"])
    loop = LoopComponent(_id="loop")
    loop.set(data=items.create_list)
    parse = ParserComponent(_id="parse", mode="Stringify")
    parse.set(input_data=loop.item_output)
    alpha = Echo(_id="alpha")
    beta = Echo(_id="beta")
    alpha.set(incoming=parse.parse_combined_text, loopback=beta.echo)
    beta.set(incoming=alpha.echo)
    to_data = MessageToDataComponent(_id="to_data")
    to_data.set(message=beta.echo)
    loop.set(item=to_data.convert_message_to_data)
    done = Done(_id="done")
    done.set(value=loop.done_output)

    with pytest.raises(ValueError, match="cycle") as refused:
        _flow(items, loop, parse, alpha, beta, to_data, done).prepare()

    cycle = str(refused.value).split("controls: ")[1]
    assert "(alpha)" in cycle
    assert "(loop)" not in cycle
