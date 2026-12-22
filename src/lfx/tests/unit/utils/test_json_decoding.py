import json

import meteorjson
import pytest
from lfx.utils.json_decoding import decode_json

DOCUMENTS = [
    b"{}",
    b'{"session_id": "s1", "tweaks": null}',
    b'{"session_id": "s1", "session_id": "s2"}',
    b'{"input_value": "hello"}\r\n',
    b'{"tweaks":{"Model-1":{"values":[0.30000000000000004,1e99,-0.0,5e-324,1e-400]}}}',
    b"[0.30000000000000004,1e99,-0.0,2.2250738585072014e-99]",
    b'{"input_value": "1234567890123456789"}',
    b"[1, -0, 1.0, 1e2, 9223372036854775807, 18446744073709551615, 1000000000000000000]",
    b"18446744073709551616",
    b"-9223372036854775809",
    b"123456789012345678901234567890.5",
    b"1.7976931348623157e308",
    b"1.7976931348623159e308",
    b'{"temperature": 1E+400}',
    b'{"temperature": -1e400}',
    b'{"session_id": 1e400, "session_id": "s1"}',
    b'{"seed": 18446744073709551616, "seed": "s"}',
    b'{"unknown_field": NaN}',
    b"Infinity",
    b"-Infinity",
    b'"\\ud800"',
    b'"\\ud83d\\ude00"',
    b'"a\\u0000b"',
    b'{"nodes":[-1.25e+0400,0]}',
    b'{"scores": [0.0020353564437605998, 1234567890123456789e300]}',
    b'{"scores": [0.0020353564437605998, 18446744073709551616]}',
    b'{"input_value": "\xff"}',
    b"\xef\xbb\xbf{}",
    b'{"input_value": "unterminated',
    b'{"session_id": "s1"} extra',
    b"",
    b"  ",
    b"01",
    b'"a\x01b"',
    b"'a'",
    b"[1,]",
]


def _outcome(decode, data):
    try:
        return "value", repr(decode(data))
    except json.JSONDecodeError as exc:
        return "error", exc.msg, exc.pos


@pytest.mark.parametrize("document", DOCUMENTS)
@pytest.mark.parametrize("as_input", [bytes, bytearray, lambda raw: raw.decode("utf-8", "replace")])
def test_matches_meteorjson(document, as_input):
    data = as_input(document)

    assert _outcome(decode_json, data) == _outcome(meteorjson.loads, data)


@pytest.mark.parametrize(
    "document",
    [
        {"value": 1.25},
        {"id": "00000000-0e4e-4223-8000-000000000000", "hash": "00000e111a"},
        {"score": 0.0020353564437605998, "text": "12345678901234567890123"},
    ],
)
def test_ordinary_documents_use_jiter(monkeypatch, document):
    def unexpected_fallback(data):
        pytest.fail(f"Unexpected fallback for {type(data).__name__}")

    monkeypatch.setattr(meteorjson, "loads", unexpected_fallback)
    text = json.dumps(document)
    for data in (text, text.encode(), bytearray(text.encode())):
        assert decode_json(data) == document


def test_memoryview_decodes():
    assert decode_json(memoryview(b'{"active": true}')) == {"active": True}


def test_integers_past_64_bits_become_floats():
    parsed = decode_json(b'{"seed": 18446744073709551616, "low": -9223372036854775809}')
    assert all(isinstance(value, float) for value in parsed.values())
    assert parsed == {"seed": 1.8446744073709552e19, "low": -9.223372036854776e18}


@pytest.mark.parametrize("document", [b"1e400", b'{"a": [1.7976931348623159e308]}', b'{"a": 1E+400, "a": 1}'])
def test_overflowing_numbers_are_rejected(document):
    with pytest.raises(json.JSONDecodeError):
        decode_json(document)


@pytest.mark.parametrize("opening", ["[", '{"a":'])
def test_nesting_up_to_1024_levels_decodes(opening):
    closing = "]" if opening == "[" else "}"
    inner = "" if opening == "[" else "1"

    assert decode_json(opening * 1024 + inner + closing * 1024)
    with pytest.raises(json.JSONDecodeError):
        decode_json(opening * 1025 + inner + closing * 1025)


def test_duplicate_keys_keep_the_last_value():
    assert decode_json('{"session_id": "s1", "nested": {"a": 1, "a": 2}, "session_id": "s2"}') == {
        "session_id": "s2",
        "nested": {"a": 2},
    }


def test_error_message_does_not_quote_the_document():
    with pytest.raises(json.JSONDecodeError) as exc_info:
        decode_json(b'{"token": "private-value" x}')

    assert "private-value" not in str(exc_info.value)


def test_lone_surrogate_in_str_raises_decode_error():
    data = '"\ud800"'

    assert _outcome(decode_json, data) == _outcome(meteorjson.loads, data)
    assert _outcome(decode_json, data)[0] == "error"
