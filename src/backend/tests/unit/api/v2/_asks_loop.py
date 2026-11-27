"""A loop vertex that asks for a decision. The module is the component's code, so everything it needs is here.

It stops its `loop` branch, whose body feeds back to it, which marks it inactive, as While Loop does.
"""

from lfx.custom import Component
from lfx.io import HandleInput, Output
from lfx.schema.data import Data
from lfx.schema.message import Message


class AsksLoop(Component):
    display_name = "Asks Loop"
    name = "AsksLoop"
    inputs = [HandleInput(name="state", display_name="State", input_types=["Message"])]
    outputs = [
        Output(display_name="Loop", name="loop", method="loop_output", allows_loop=True, group_outputs=True),
        Output(display_name="Done", name="done", method="done_output", group_outputs=True),
    ]

    def loop_output(self) -> Data:
        self.stop("loop")
        return Data(text="")

    def done_output(self) -> Message:
        request_id = f"{self._id}:{self.graph.run_id}"
        decision = getattr(self.graph, "human_input_decisions", {}).get(request_id)
        if decision is None:
            self.graph.request_pause(
                reason="human_input_required",
                data={
                    "request_id": request_id,
                    "kind": "node_input",
                    "prompt": "Go on?",
                    "options": [{"action_id": "approve", "label": "Approve"}],
                    "allowed_decisions": ["approve"],
                },
            )
            return Message(text="")
        return Message(text=f"{self.state.text}: {decision['action_id']}")


class Body(Component):
    display_name = "Body"
    name = "Body"
    inputs = [HandleInput(name="item", display_name="Item", input_types=["Data"])]
    outputs = [Output(display_name="Out", name="out", method="work")]

    def work(self) -> Data:
        return self.item
