"""Keys never reach the voice provider, and the names its tools need still do."""

import json

import pytest
from langflow.voice_control.redact import HIDDEN, redact

# Built at run time, so that no scanner takes them for real keys.
SHORT = "sk-" + "a1" * 6
OPENAI = "sk-" + "proj-" + "a1B2" * 10
GOOGLE = "AI" + "za" + "Sy1_" * 8 + "abc"
RANDOM = "a1b2c3d4" * 5
URL_SAFE = "Zx9kQ7Lm2Pw4Rt6Yb8Nc-Vd1Fg3Hj5_Ks7Tq9Uz2"


@pytest.mark.parametrize("key", [SHORT, OPENAI, GOOGLE, RANDOM, URL_SAFE])
@pytest.mark.parametrize("around", ["bad key {}", "key={}", '"{}"', "first line\n{}", "({})."])
def test_a_key_is_hidden_in_plain_text_and_in_json(key, around):
    text = around.format(key)
    for shown in (redact(text), redact(json.dumps({"error": text}))):
        assert key not in shown
        assert HIDDEN in shown


def test_a_private_key_is_hidden_whole():
    pem = "-----BEGIN " + "PRIVATE KEY-----\n" + "abc/DEF+\n" * 5 + "-----END " + "PRIVATE KEY-----"
    assert redact(json.dumps({"key": pem})) == json.dumps({"key": HIDDEN})


@pytest.mark.parametrize(
    "text",
    [
        "3f2b8c1e-5a4d-4e6f-9b7a-0c1d2e3f4a5b",
        "KnowledgeBaseRetrievalComponent-a1B2c",
        "skip_validation_of_empty_rows",
        "sk-learn",
        "meta-llama-3-1-405b-instruct-maas-preview",
        "a_very_long_field_name_with_a_number_2_in_it",
        '{"id": "ChatInput-Xy12z", "path": "C:\\\\new\\\\flows"}',
    ],
)
def test_names_and_ids_the_tools_need_stay(text):
    assert redact(text) == text
