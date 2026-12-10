"""The run inspector's value walker and span matching, without a database."""

from __future__ import annotations

import copy
from uuid import uuid4

import pytest
from langflow.services.database.models.traces.model import SpanTable
from langflow.services.tracing.inspection import (
    MAX_VALUE_DEPTH,
    REDACTION_MARKERS,
    _match_component_spans,
    _split_outputs,
    inspect_value,
)
from langflow.services.tracing.native import (
    COMPONENT_EXECUTION_ATTRIBUTE,
    COMPONENT_ID_ATTRIBUTE,
    COMPONENT_LOGS_KEY,
    COMPONENT_OUTPUT_NAMES_ATTRIBUTE,
)
from langflow.services.tracing.span_sorting import resolve_span_uuid

LIMITS = {"max_text_length": 20, "max_items_length": 3}


def _annotations(result) -> list[tuple[list, str, int | None]]:
    return [(a.path, a.kind, a.original_length) for a in result.annotations]


class TestInspectValue:
    @pytest.mark.parametrize("empty", ["", [], {}, 0, 0.0, False, None])
    def test_empty_values_are_returned_unchanged_without_annotations(self, empty):
        result = inspect_value({"field": empty}, **LIMITS)

        assert result.value == {"field": empty}
        assert result.annotations == []

    @pytest.mark.parametrize(
        "key",
        ["api_key", "openai_api_key", "password", "Authorization", "access_token", "client_secret", "private-key"],
    )
    def test_values_under_credential_like_keys_are_withheld(self, key):
        result = inspect_value({"config": {key: "plain-value", "model": "gpt"}}, **LIMITS)

        assert result.value == {"config": {key: None, "model": "gpt"}}
        assert _annotations(result) == [(["config", key], "redacted", None)]

    def test_a_whole_object_under_a_credential_like_key_is_withheld(self):
        result = inspect_value({"auth": {"type": "bearer", "value": "abc"}}, **LIMITS)

        assert result.value == {"auth": None}
        assert _annotations(result) == [(["auth"], "redacted", None)]

    def test_harmless_keys_that_end_like_tokens_are_kept(self):
        result = inspect_value({"max_tokens": 256, "author": "ada"}, **LIMITS)

        assert result.value == {"max_tokens": 256, "author": "ada"}
        assert result.annotations == []

    @pytest.mark.parametrize("marker", sorted(REDACTION_MARKERS))
    def test_known_mask_strings_become_redacted_annotations_and_drop_the_text(self, marker):
        result = inspect_value({"headers": [{"key": "X-Token-Name", "value": marker}]}, **LIMITS)

        assert result.value == {"headers": [{"key": "X-Token-Name", "value": None}]}
        assert _annotations(result) == [(["headers", 0, "value"], "redacted", None)]

    def test_text_containing_a_mask_is_left_as_text(self):
        """A registered secret replaced inside a sentence already reads as masked."""
        result = inspect_value({"text": "key is **********"}, max_text_length=None, max_items_length=None)

        assert result.value == {"text": "key is **********"}
        assert result.annotations == []

    def test_long_text_is_cut_with_its_original_length(self):
        result = inspect_value({"text": "x" * 50}, **LIMITS)

        assert result.value == {"text": "x" * 20}
        assert _annotations(result) == [(["text"], "truncated", 50)]

    def test_long_arrays_are_cut_with_their_original_length(self):
        result = inspect_value({"rows": [{"n": n} for n in range(10)]}, **LIMITS)

        assert result.value == {"rows": [{"n": 0}, {"n": 1}, {"n": 2}]}
        assert _annotations(result) == [(["rows"], "truncated", 10)]

    def test_values_at_the_limits_are_not_truncated(self):
        result = inspect_value({"text": "x" * 20, "rows": [1, 2, 3]}, **LIMITS)

        assert result.value == {"text": "x" * 20, "rows": [1, 2, 3]}
        assert result.annotations == []

    def test_no_limits_keeps_everything(self):
        result = inspect_value({"text": "x" * 50, "rows": list(range(10))}, max_text_length=None, max_items_length=None)

        assert result.value == {"text": "x" * 50, "rows": list(range(10))}
        assert result.annotations == []

    def test_depth_is_capped_with_an_unserializable_annotation(self):
        value: dict = {"leaf": "bottom"}
        for _ in range(MAX_VALUE_DEPTH + 3):
            value = {"next": value}

        result = inspect_value(value, **LIMITS)

        [annotation] = result.annotations
        assert annotation.kind == "unserializable"
        assert annotation.path == ["next"] * (MAX_VALUE_DEPTH + 1)
        node = result.value
        for _ in range(MAX_VALUE_DEPTH):
            node = node["next"]
        assert node == {"next": None}

    def test_the_stored_record_is_not_changed(self):
        record = {
            "api_key": "plain-value",  # pragma: allowlist secret
            "masked": "**********",
            "text": "y" * 40,
            "rows": [[1, 2, 3, 4, 5]],
        }
        before = copy.deepcopy(record)

        inspect_value(record, **LIMITS)

        assert record == before

    def test_paths_use_numbers_for_array_indexes_and_strings_for_keys(self):
        result = inspect_value({"0": ["a", {"secret": "s"}]}, **LIMITS)

        assert _annotations(result) == [(["0", 1, "secret"], "redacted", None)]

    def test_a_top_level_mask_string_is_redacted_at_the_root(self):
        result = inspect_value("*****", **LIMITS)

        assert result.value is None
        assert _annotations(result) == [([], "redacted", None)]


def _span(**fields) -> SpanTable:
    defaults = {"name": "Component", "trace_id": uuid4(), "inputs": {}, "outputs": None, "attributes": {}}
    return SpanTable(**{**defaults, **fields})


class TestSplitOutputs:
    def test_outputs_come_from_the_recorded_output_names(self):
        span = _span(
            outputs={"message": "hi", "error": "boom", "logs": [{"message": "x"}]},
            error="boom",
            attributes={COMPONENT_OUTPUT_NAMES_ATTRIBUTE: ["message"]},
        )

        assert _split_outputs(span) == ({"message": "hi"}, [{"message": "x"}])

    def test_an_output_named_error_stays_an_output(self):
        span = _span(outputs={"error": "a value"}, attributes={COMPONENT_OUTPUT_NAMES_ATTRIBUTE: ["error"]})

        assert _split_outputs(span) == ({"error": "a value"}, [])

    def test_an_output_named_logs_stays_an_output(self):
        span = _span(outputs={"logs": "v"}, attributes={COMPONENT_OUTPUT_NAMES_ATTRIBUTE: ["logs"]})

        assert _split_outputs(span) == ({"logs": "v"}, [])

    def test_logs_beside_an_output_named_logs_are_read_from_their_own_key(self):
        span = _span(
            outputs={"logs": "v", COMPONENT_LOGS_KEY: [{"message": "x"}]},
            attributes={COMPONENT_OUTPUT_NAMES_ATTRIBUTE: ["logs"]},
        )

        assert _split_outputs(span) == ({"logs": "v"}, [{"message": "x"}])

    def test_a_build_with_no_outputs_is_recorded_as_empty(self):
        span = _span(outputs=None, attributes={COMPONENT_OUTPUT_NAMES_ATTRIBUTE: []})

        assert _split_outputs(span) == ({}, [])

    def test_a_build_that_never_reported_has_no_outputs(self):
        span = _span(outputs=None, attributes={COMPONENT_ID_ATTRIBUTE: "Chat-1"})

        assert _split_outputs(span) == (None, [])

    def test_legacy_spans_drop_the_merged_error_only_when_the_span_failed(self):
        failed = _span(outputs={"result": 1, "error": "boom", "logs": []}, error="boom")
        succeeded = _span(outputs={"result": 1, "error": "a value"})

        assert _split_outputs(failed) == ({"result": 1}, [])
        assert _split_outputs(succeeded) == ({"result": 1, "error": "a value"}, [])


class TestMatchComponentSpans:
    def test_attribute_matches_report_their_execution(self):
        run_id = uuid4()
        first, second, other = uuid4(), uuid4(), uuid4()
        spans = [
            (first, {COMPONENT_ID_ATTRIBUTE: "Echo-1", COMPONENT_EXECUTION_ATTRIBUTE: 1}),
            (second, {COMPONENT_ID_ATTRIBUTE: "Echo-1", COMPONENT_EXECUTION_ATTRIBUTE: 2}),
            (other, {COMPONENT_ID_ATTRIBUTE: "Echo-10", COMPONENT_EXECUTION_ATTRIBUTE: 1}),
        ]

        assert _match_component_spans(run_id, "Echo-1", spans) == {
            first: (1, "attribute"),
            second: (2, "attribute"),
        }

    def test_legacy_spans_match_by_derived_span_id_including_repeats(self):
        run_id = uuid4()
        first = resolve_span_uuid("Echo-1", run_id)
        second = resolve_span_uuid("Echo-1#2", run_id)
        unrelated = resolve_span_uuid("Echo-10", run_id)
        spans = [(first, {}), (second, {"gen_ai.usage.input_tokens": 3}), (unrelated, None)]

        assert _match_component_spans(run_id, "Echo-1", spans) == {
            first: (1, "derived_span_id"),
            second: (2, "derived_span_id"),
        }

    def test_a_span_naming_another_component_is_never_matched_by_its_id(self):
        run_id = uuid4()
        span_id = resolve_span_uuid("Echo-1", run_id)

        assert _match_component_spans(run_id, "Echo-1", [(span_id, {COMPONENT_ID_ATTRIBUTE: "Other-2"})]) == {}
