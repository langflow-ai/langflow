import json

import pytest
from langflow.api.v2.json_preview import (
    MAX_ACTIVE_MESSAGES,
    MAX_PREVIEW_CHARS,
    MIN_STEP_CHARS,
    SLOW_STREAM_SECONDS,
    SLOW_STREAM_STEP_CHARS,
    JsonPreviewStream,
    PlaygroundJsonPreviews,
)


def feed(stream: JsonPreviewStream, text: str, *, step: int = 1) -> list[tuple[int, str]]:
    updates = []
    for end in range(step, len(text) + step, step):
        preview = stream.update(text[end - step : end])
        if preview is not None:
            updates.append((min(end, len(text)), preview))
    return updates


def test_object_with_open_string_previews_the_text_so_far():
    assert JsonPreviewStream().update('{"name": "Ada", "bio": "Wrote the first prog') == json.dumps(
        {"name": "Ada", "bio": "Wrote the first prog"}, indent=2
    )


def test_array_with_dangling_comma_previews_the_complete_items():
    assert JsonPreviewStream().update("[1, 2, ") == "[\n  1,\n  2\n]"


def test_incomplete_literals_and_keys_keep_the_stream_open():
    stream = JsonPreviewStream()
    assert stream.update('{"ok": tr') is None
    assert stream.update('ue, "items": [1, 2, 3') == json.dumps({"ok": True, "items": [1, 2, 3]}, indent=2)


def test_leading_whitespace_is_skipped():
    stream = JsonPreviewStream()
    assert stream.update("\n  ") is None
    assert stream.update('{"a": 123') == '{\n  "a": 123\n}'


def test_text_that_does_not_start_like_json_is_never_previewed():
    stream = JsonPreviewStream()
    assert stream.update("Sure, here you go: ") is None
    assert stream.update('{"a": 1}' * 20) is None


def test_short_streams_show_values_instead_of_empty_containers():
    updates = feed(JsonPreviewStream(), '{"answer":"a short answer"}')
    assert updates
    assert all(json.loads(preview)["answer"] for _, preview in updates)
    assert not feed(JsonPreviewStream(), "[a link](https://example.org)")
    assert not feed(JsonPreviewStream(), "   [1](https://example.org)")


def test_float_overflow_clears_an_existing_preview():
    stream = JsonPreviewStream()
    assert stream.update('["first"') is not None
    assert stream.update(", 1e400]") == ""


def test_invalid_json_before_any_preview_has_nothing_to_clear():
    stream = JsonPreviewStream()
    assert stream.update("{bad") is None
    assert stream.update('{"a": 1}' + " " * 200) is None


def test_invalid_json_after_a_preview_clears_it_once():
    stream = JsonPreviewStream()
    assert stream.update('{"a": "x') is not None
    assert stream.update("y" * 100 + '", bad') == ""
    assert stream.update("y" * 400) is None


def test_previews_are_spaced_by_at_least_the_minimum_step():
    stream = JsonPreviewStream()
    assert stream.update('["start') is not None
    assert stream.update("a" * (MIN_STEP_CHARS - 1)) is None
    assert stream.update("b") is not None


def test_fast_streams_bound_total_reparsed_text(monkeypatch):
    monkeypatch.setattr("langflow.api.v2.json_preview.monotonic", lambda: 0.0)
    text = "[" + ", ".join(["1"] * 8000)
    updates = feed(JsonPreviewStream(), text)
    assert len(updates) > 1
    source_sizes = [size for size, _ in updates]
    assert sum(source_sizes) < len(text) * 6


def test_slow_streams_refresh_before_the_next_geometric_step(monkeypatch):
    now = 0.0
    monkeypatch.setattr("langflow.api.v2.json_preview.monotonic", lambda: now)
    stream = JsonPreviewStream()
    assert stream.update('["' + "a" * 24_000) is not None
    assert stream.update("b" * SLOW_STREAM_STEP_CHARS) is None
    now += SLOW_STREAM_SECONDS
    preview = stream.update("c")
    assert preview is not None
    assert json.loads(preview)[0].endswith("bc")
    now += SLOW_STREAM_SECONDS
    assert stream.update("d") is None


def test_pretty_print_expansion_slows_preview_updates():
    text = "[" + "1," * 6000 + "1]"
    updates = feed(JsonPreviewStream(), text, step=16)
    assert len(json.loads(updates[-1][1])) > 3000
    assert sum(len(preview) for _, preview in updates) < len(text) * 7


def test_every_preview_is_valid_json():
    text = json.dumps({"rows": [{"id": index, "note": "n" * 7} for index in range(60)]})
    updates = feed(JsonPreviewStream(), text, step=7)
    assert updates
    for _, preview in updates:
        assert isinstance(json.loads(preview), dict)


def test_text_after_a_complete_value_is_not_hidden_behind_a_preview():
    stream = JsonPreviewStream()
    assert stream.update('{"a": 1}') == '{\n  "a": 1\n}'
    assert stream.update("\n\nHere is what that means for you, in plain words.") == ""

    other = JsonPreviewStream()
    assert other.update('{"a": 1} and then some text') is None


def test_trailing_whitespace_after_a_complete_value_is_fine():
    assert JsonPreviewStream().update('{"a": 1}\n  ') == '{\n  "a": 1\n}'


def test_nesting_deeper_than_the_parser_allows_clears_the_preview():
    stream = JsonPreviewStream()
    assert stream.update("[[[") is not None
    assert stream.update("[" * 400) == ""


def test_nan_is_not_previewed():
    assert JsonPreviewStream().update("[NaN") is None


def test_text_past_the_size_cap_clears_the_preview():
    stream = JsonPreviewStream()
    assert stream.update('["a') is not None
    assert stream.update("a" * MAX_PREVIEW_CHARS) == ""


def test_preview_past_the_size_cap_clears_the_preview():
    stream = JsonPreviewStream()
    assert stream.update("[1") is not None
    dense = ",1" * 12_000
    assert len(dense) < MAX_PREVIEW_CHARS
    assert stream.update(dense) == ""


def test_unicode_is_kept_readable():
    assert JsonPreviewStream().update('{"greeting": "olá 世界') == '{\n  "greeting": "olá 世界"\n}'


def test_literal_lone_surrogate_clears_the_preview():
    stream = JsonPreviewStream()
    assert stream.update('["text') is not None
    assert stream.update(" with a lone surrogate \ud800") == ""


def partial(message_id, sender="Machine"):
    return {"id": message_id, "sender": sender, "properties": {"state": "partial"}}


def test_interleaved_messages_keep_separate_buffers_across_partial_updates():
    previews = PlaygroundJsonPreviews()
    original = {"id": "first", "chunk": '{"name":"A'}
    previews.mirror("add_message", {**partial("first"), "text": original["chunk"]})
    previews.mirror("token", original)
    assert "json_preview" not in original
    previews.mirror("add_message", partial("second"))
    second = previews.mirror("token", {"id": "second", "chunk": "[2"})
    assert json.loads(second["json_preview"]) == [2]
    previews.mirror("add_message", partial("first"))
    first = previews.mirror("token", {"id": "first", "chunk": 'da Lovelace"}'})
    assert json.loads(first["json_preview"]) == {"name": "Ada Lovelace"}


@pytest.mark.parametrize("event", ["remove_message", "add_message", "error"])
def test_only_active_machine_messages_can_preview(event):
    previews = PlaygroundJsonPreviews()
    previews.mirror("add_message", partial("user", sender="User"))
    previews.mirror("add_message", partial("finished"))
    previews.mirror(event, {"id": "finished", "sender": "Machine", "properties": {"state": "complete"}})
    for message_id in ("user", "unknown", "finished", "", None):
        token = {"id": message_id, "chunk": "[42"}
        assert previews.mirror("token", token) == token
        assert "json_preview" not in token


def test_active_message_limit_releases_capacity_after_completion():
    previews = PlaygroundJsonPreviews()
    for index in range(MAX_ACTIVE_MESSAGES):
        previews.mirror("add_message", partial(str(index)))
    previews.mirror("add_message", partial("extra"))
    assert "json_preview" not in previews.mirror("token", {"id": "extra", "chunk": "[1"})
    previews.mirror("remove_message", {"id": "0"})
    previews.mirror("add_message", partial("next"))
    assert "json_preview" in previews.mirror("token", {"id": "next", "chunk": "[2"})
