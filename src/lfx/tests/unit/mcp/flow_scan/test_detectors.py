"""Secret, personal-data and URL detectors.

Fake secrets are assembled at run time from low-entropy pieces so the repository's
own secret scanner never sees a key-shaped literal in this file.
"""

from __future__ import annotations

import pytest
from lfx.mcp.flow_scan.detectors import (
    MAX_HITS_PER_FIELD,
    field_text,
    find_secrets,
    header_credentials,
    internal_host,
    mask,
    redact_sensitive_text,
    url_credentials,
    urls_in,
)
from lfx.mcp.flow_scan.personal_data import card_is_valid, cpf_is_valid, find_personal_data


def fake(prefix: str, length: int = 36) -> str:
    return prefix + ("Ab3" * length)[:length]


KEYS = {
    "Anthropic API key": fake("sk-" + "ant-"),
    "OpenAI-style API key": fake("sk-" + "proj-"),
    "AWS access key": "AK" + "IA" + "Q" * 16,
    "GitHub token": fake("gh" + "p_"),
    "Slack token": fake("xo" + "xb-"),
    "Google API key": "AI" + "za" + ("Bc9" * 12)[:35],
    "Stripe live key": fake("sk" + "_live_"),
    "Hugging Face token": fake("h" + "f_"),
    "Groq API key": fake("gs" + "k_"),
    "private key": "-----BEGIN " + "RSA PRIVATE" + " KEY-----",
    "JSON Web Token": "ey" + "J" + "a" * 12 + ".ey" + "J" + "b" * 12 + "." + "c" * 12,
}


@pytest.mark.parametrize(("kind", "secret"), list(KEYS.items()))
def test_each_known_key_format_is_found_and_masked(kind: str, secret: str) -> None:
    hits = find_secrets(f"config before {secret} after")

    assert [hit.kind for hit in hits] == [kind]
    assert secret not in hits[0].sample


def test_an_anthropic_key_is_reported_once_not_also_as_an_openai_key() -> None:
    hits = find_secrets(KEYS["Anthropic API key"])

    assert [hit.kind for hit in hits] == ["Anthropic API key"]


def test_a_key_glued_inside_a_longer_word_is_not_a_key() -> None:
    assert find_secrets("prefix" + fake("sk-" + "proj-")) == []


@pytest.mark.parametrize(
    "value",
    ["Zx9" + "kq7" + "Lm2", "P@ss" + "w0rd" + "2024"],
)
def test_a_password_assignment_with_letters_and_digits_is_found(value: str) -> None:
    hits = find_secrets("db pass" + "word: " + value)

    assert [hit.kind for hit in hits] == ["password or key in plain text"]
    assert value not in hits[0].sample


@pytest.mark.parametrize(
    "text",
    [
        "If asked for the pass" + "word: politely decline.",
        "pass" + "word=OPENAI_API_KEY",
        "pass" + "word: {user_password}",
        "pass" + "word: ********",
        "pass" + "word: $DB_PASSWORD",
        "pass" + "word: <your-password-here>",
        "token_count: 12345678",
    ],
)
def test_variable_names_slots_masks_and_prose_are_not_passwords(text: str) -> None:
    assert find_secrets(text) == []


def test_an_opaque_bearer_token_in_headers_is_found_and_masked() -> None:
    token = "a1B2" * 6
    headers = [{"key": "Authorization", "value": "Bear" + "er " + token}]

    hits = find_secrets(field_text(headers))

    assert [hit.kind for hit in hits] == ["bearer token"]
    assert token not in hits[0].sample
    assert token not in redact_sensitive_text("Authorization: Bear" + "er " + token)


@pytest.mark.parametrize("value", ["{token}", "YOUR_TOKEN_HERE", "$API_TOKEN", "short1"])
def test_bearer_placeholders_are_not_tokens(value: str) -> None:
    assert find_secrets("Authorization: Bear" + "er " + value) == []


def test_lowercase_secrets_are_not_mistaken_for_variable_names() -> None:
    assert find_secrets("api_" + "key = " + "abc123def456ghi")


def test_hits_per_field_are_capped() -> None:
    text = " ".join(fake("sk-" + "proj-") + str(index) for index in range(100))

    assert len(find_secrets(text)) == MAX_HITS_PER_FIELD


@pytest.mark.parametrize(
    ("number", "valid"),
    [("529.982.247-25", True), ("52998224725", True), ("529.982.247-26", False), ("111.111.111-11", False)],
)
def test_cpf_check_digits(number: str, *, valid: bool) -> None:
    assert cpf_is_valid(number) is valid


@pytest.mark.parametrize(
    ("number", "valid"),
    [
        ("4539 5260 1815 9083", True),
        ("5425-3016-6131-8608", True),
        ("4111 1111 1111 1111", False),
        ("5555-5555-5555-4444", False),
        ("4111 1111 1111 1112", False),
        ("1234 5678 9012 3452", False),
    ],
)
def test_card_numbers_need_luhn_and_a_network_prefix(number: str, *, valid: bool) -> None:
    assert card_is_valid(number) is valid


def test_personal_data_is_found_and_masked() -> None:
    text = (
        "Customer maria.silva@gmail.com, CPF 529.982.247-25, card 4539 5260 1815 9083, "
        "SSN 536-22-8726, phone (11) 98765-4321, CNPJ 11.222.333/0001-81"
    )

    hits = find_personal_data(text)

    kinds = sorted(hit.kind for hit in hits)
    assert kinds == [
        "CPF",
        "US Social Security number",
        "email address",
        "payment card number",
        "phone number",
    ]
    samples = " ".join(hit.sample for hit in hits)
    for raw in ("maria.silva", "529.982.247-25", "4539 5260 1815 9083", "536-22-8726", "98765-4321"):
        assert raw not in samples


@pytest.mark.parametrize(
    "text",
    [
        "Write to support@example.com",
        "Questions? suporte@minhaempresa.com.br or noreply@vendor.io",
        "Order 529.982.247-26 shipped",
        "Invoice 1234 5678 9012 3452",
        "Version 1.10.3 released 2026-12-01",
        "Ticket ID 000-00-0000",
    ],
)
def test_placeholders_and_numbers_that_fail_checksums_are_not_personal_data(text: str) -> None:
    assert find_personal_data(text) == []


def test_redaction_keeps_the_text_and_masks_secrets_and_personal_data() -> None:
    secret = KEYS["OpenAI-style API key"]
    text = f"Use key {secret} and email ana.souza@empresa.com.br for CPF 529.982.247-25."

    redacted = redact_sensitive_text(text)

    assert redacted.startswith("Use key ")
    assert secret not in redacted
    assert "ana.souza" not in redacted
    assert "529.982.247-25" not in redacted
    assert "a***@e***.br" in redacted


def test_short_values_show_no_characters_and_long_keys_only_their_ends() -> None:
    assert mask("abcdefgh") == "[hidden, 8 chars]"
    assert mask("abcdefghijklmnopqrst") == "abcd…st (20 chars)"
    assert mask("abcdefghijklmnopqrst", show_ends=False) == "[hidden, 20 chars]"


def test_passwords_never_show_any_character() -> None:
    [hit] = find_secrets("db pass" + "word: " + "Zx9kq7Lm2")

    assert hit.sample == "[hidden, 9 chars]"


def test_every_copy_of_personal_data_is_redacted_even_past_the_hit_cap() -> None:
    cpf = "529.982.247-25"
    emails = " ".join(f"person{index}@gmail.com" for index in range(25))

    repeated = redact_sensitive_text(f"CPF {cpf} and again {cpf}")
    crowded = redact_sensitive_text(f"{emails} CPF {cpf}")

    assert cpf not in repeated
    assert cpf not in crowded
    assert "person24@gmail.com" not in crowded


def test_credentials_in_urls_are_redacted() -> None:
    secret, token, signature = "Sup3r" + "S3cret9", "abcd" + "EFGH1234", "zz99" + "yy88xx77"
    url = f"https://admin:{secret}@10.0.0.5/api?to" + f"ken={token}&amp;si" + f"g={signature}"

    redacted = redact_sensitive_text(f"Call {url} now")

    assert secret not in redacted
    assert token not in redacted
    assert signature not in redacted
    assert "10.0.0.5/api" in redacted


def test_a_long_token_after_a_keyword_is_redacted_whole() -> None:
    jwt = "ey" + "J" + "a" * 300 + ".ey" + "J" + "b" * 500 + "." + "c" * 86

    redacted = redact_sensitive_text("access_" + "token: " + jwt)

    assert "b" * 50 not in redacted
    assert "c" * 50 not in redacted


@pytest.mark.parametrize(
    "text",
    [
        '{"api' + 'Key": "' + "abc123def456ghi" + '"}',
        "client_" + "secret=" + "Zz9Yy8Xx7Ww6",
        "aws_secret_" + "access_key=" + "wJalrXUtnFEMI2K7MDENG",
        "Authorization: To" + "ken " + "abc123def456ghi789",
        "Authorization: Bas" + "ic " + "dXNlcjpwYXNzMTIz",
    ],
)
def test_json_keys_prefixed_names_and_auth_schemes_are_found(text: str) -> None:
    assert find_secrets(text)
    assert redact_sensitive_text(text) != text


def test_credentials_in_header_rows_are_found() -> None:
    rows = [
        {"key": "X-API-Key", "value": "abc123" + "def456"},
        {"key": "Ocp-Apim-Subscription-Key", "value": "f00d" + "cafe1234"},
        {"key": "Accept", "value": "application/json"},
        {"key": "Authorization", "value": "{token}"},
    ]

    kinds = [hit.kind for hit in header_credentials(rows)]

    assert kinds == ["credential under X-API-Key", "credential under Ocp-Apim-Subscription-Key"]
    assert header_credentials({"Authorization": "Bear" + "er " + "a1B2" * 5})


@pytest.mark.parametrize(
    ("url", "credential"),
    [
        ("https://admin:" + "s3cr" + "etvalue@db.example.org/x", "user and password in the URL"),
        ("https://api.example.org/v1?api_" + "key=" + "Ab3Ab3Ab3Ab3", "'api_key' query parameter"),
        ("https://api.example.org/v1?api_key={key}", ""),
        ("https://api.example.org/v1?page=2", ""),
        ("https://[broken/", ""),
    ],
)
def test_credentials_in_urls(url: str, credential: str) -> None:
    assert url_credentials(url) == credential


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("http://169.254.169.254/latest/meta-data/", "169.254.169.254"),
        ("http://localhost:7860/api", "localhost"),
        ("http://10.0.0.5/admin", "10.0.0.5"),
        ("http://metadata.google.internal/computeMetadata/v1/", "metadata.google.internal"),
        ("https://api.openai.com/v1", ""),
        ("https://8.8.8.8/dns", ""),
        ("not a url", ""),
    ],
)
def test_internal_hosts(url: str, host: str) -> None:
    assert internal_host(url) == host


def test_urls_are_cut_at_trailing_punctuation() -> None:
    assert urls_in("See (https://example.org/a), then http://x.org/b.") == ["https://example.org/a", "http://x.org/b"]


def test_field_text_flattens_rows_and_stops_at_the_limit() -> None:
    value = [{"name": "a", "note": ["b", {"deep": "c"}]}, 42, None, "d"]

    assert field_text(value).split("\n") == ["a", "b", "c", "d"]
    assert len(field_text(["x" * 50] * 10, limit=120)) == 120


def test_a_company_tax_id_is_not_personal_data() -> None:
    assert find_personal_data("Fornecedor ACME, CNPJ 11.222.333/0001-81") == []


@pytest.mark.parametrize(
    "text",
    [
        "## Basic Configuration",
        "Token Optimization tips",
        "Bearer Authentication is used",
        "token_" + "limit: 1500tokens",
        "max_tokens: 4096",
    ],
)
def test_ordinary_words_around_auth_schemes_are_not_secrets(text: str) -> None:
    assert find_secrets(text) == []


def test_a_private_key_is_masked_from_header_to_footer() -> None:
    body = "MIIEow" + "IBAAKCAQEA" + "x" * 200
    pem = "-----BEGIN " + "RSA PRIVATE" + " KEY-----\n" + body + "\n-----END " + "RSA PRIVATE" + " KEY-----"

    assert [hit.kind for hit in find_secrets(f"key: {pem}")] == ["private key"]
    assert body not in redact_sensitive_text(f"use {pem} to sign")


def test_a_curl_user_password_is_found() -> None:
    [hit] = find_secrets("curl -u admin:" + "S3cretPass9" + " https://api.example.org")

    assert hit.kind == "user and password in a curl command"


@pytest.mark.parametrize(
    ("url", "password"),
    [
        ("postgresql://app:" + "pw12345@db:5432/app", "pw12345"),
        ("postgresql+asyncpg://app:" + "pw12345@db:5432/app", "pw12345"),
        ("mongodb://user:" + "Secr3t@mongo/db", "Secr3t"),
        ("redis://:p4ss" + "w0rd@cache:6379", "p4ssw0rd"),
    ],
)
def test_connection_urls_with_a_password_are_credentials(url: str, password: str) -> None:
    assert url_credentials(url) == "user and password in the URL"
    assert password not in redact_sensitive_text(url)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user:password@localhost/db",
        "postgresql://postgres:postgres@localhost",
        "mysql://root:root@127.0.0.1",
    ],
)
def test_default_logins_in_urls_are_not_credentials(url: str) -> None:
    assert url_credentials(url) == ""


def test_an_email_inside_a_url_is_not_personal_data() -> None:
    assert find_personal_data("mongodb://maria.silva@gmail.com:pw@host/db") == []


def test_personal_data_is_counted_beyond_the_secret_cap() -> None:
    rows = " ".join(f"cliente{index}@gmail.com" for index in range(59))

    assert len(find_personal_data(rows)) == 59


@pytest.mark.parametrize("url", ["http://127.1/x", "http://2130706433/x", "http://100.100.100.200/latest/meta-data"])
def test_short_numeric_and_cloud_metadata_hosts_are_internal(url: str) -> None:
    assert internal_host(url)


@pytest.mark.parametrize(
    "text",
    ["flow 0b0d6b8e-6a4e-4c32-9a51-000000000008", "sha a51-0000000000084c1", "id x529.982.247-25y"],
)
def test_numbers_inside_ids_and_hashes_are_not_personal_data(text: str) -> None:
    assert find_personal_data(text) == []
