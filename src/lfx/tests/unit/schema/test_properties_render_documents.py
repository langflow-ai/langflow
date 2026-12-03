"""Tests for the ``Properties.render_documents`` presentation flag.

The flag is the opt-out for the Playground's inline rendering of
model-written diagrams and pages, so its default must stay ``True`` and
properties persisted before the field existed must deserialize to ``True``.
"""

import json

from lfx.schema.message import Message
from lfx.schema.properties import Properties


class TestRenderDocumentsDefault:
    def test_should_default_to_true_when_not_provided(self):
        assert Properties().render_documents is True

    def test_should_default_to_true_on_message_properties(self):
        assert Message(text="hi").properties.render_documents is True


class TestRenderDocumentsRoundTrip:
    def test_should_keep_false_when_round_tripped_through_model_dump(self):
        dumped = Properties(render_documents=False).model_dump()

        assert dumped["render_documents"] is False
        assert Properties.model_validate(dumped).render_documents is False

    def test_should_keep_false_when_round_tripped_through_json(self):
        raw = Properties(render_documents=False).model_dump_json()

        assert Properties.model_validate_json(raw).render_documents is False

    def test_should_keep_false_when_round_tripped_through_message_properties(self):
        message = Message(text="hi", properties=Properties(render_documents=False))

        restored = Message.model_validate(json.loads(message.model_dump_json()))

        assert restored.properties.render_documents is False

    def test_should_deserialize_to_true_when_key_absent(self):
        """Stored-history guard: rows written before the field existed."""
        legacy = {"text_color": None, "edited": False, "allow_markdown": False, "state": "complete"}

        assert Properties.model_validate(legacy).render_documents is True

    def test_should_deserialize_to_true_when_key_absent_from_message_properties(self):
        message = Message(text="hi", properties={"icon": "Bot", "allow_markdown": True})

        assert message.properties.render_documents is True


class TestRenderDocumentsStaysOutOfModelInput:
    def test_should_not_appear_in_message_text_when_disabled(self):
        message = Message(text="draw me a diagram", properties=Properties(render_documents=False))

        assert message.text == "draw me a diagram"
        assert "render_documents" not in message.text

    def test_should_not_appear_in_lc_message_when_disabled(self):
        message = Message(
            text="draw me a diagram",
            sender="User",
            properties=Properties(render_documents=False),
        )

        lc_message = message.to_lc_message()

        assert lc_message.content == "draw me a diagram"
        assert "render_documents" not in str(lc_message.content)

    def test_should_not_appear_in_ai_lc_message_when_disabled(self):
        message = Message(
            text="here is the diagram",
            sender="Machine",
            properties=Properties(render_documents=False),
        )

        lc_message = message.to_lc_message()

        assert lc_message.content == "here is the diagram"
        assert "render_documents" not in str(lc_message.content)
