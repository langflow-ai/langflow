"""Code-wireable numeric producer/consumer for durable checkpoint tests."""

from lfx.custom import Component
from lfx.io import DataInput, Output, StrInput
from lfx.schema.data import Data
from lfx.schema.message import Message


class NumericProducer(Component):
    display_name = "Numeric Producer"
    name = "NumericProducer"
    inputs = [StrInput(name="number", value="inf")]
    outputs = [Output(name="out", display_name="Out", method="produce")]

    def produce(self) -> Data:
        return Data(data={"score": float(self.number)})


class NumericConsumer(Component):
    display_name = "Numeric Consumer"
    name = "NumericConsumer"
    inputs = [DataInput(name="record")]
    outputs = [Output(name="out", display_name="Out", method="consume")]

    def consume(self) -> Message:
        return Message(text=str(self.record.data["score"] > 0))
