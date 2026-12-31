"""Shapes of keys and personal data the detectors must find, samples they must leave alone, and their cost."""

from __future__ import annotations

from time import perf_counter

import pytest
from lfx.mcp.flow_scan.detectors import find_secrets, internal_host, redact_sensitive_text, url_credentials
from lfx.mcp.flow_scan.personal_data import find_personal_data

_JWT_SAMPLE = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    ".eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ"
    ".SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
)


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("GitLab token", "glpat-" + "Ab3dE" * 5),
        ("Astra DB token", "AstraCS:" + "AbCdEfGhIjKlMnOpQrStUvWx" + ":" + "0123456789abcdef" * 4),
        ("Tavily API key", "tvly-" + "dev-" + "Ab3dE" * 6),
        ("NVIDIA API key", "nvapi-" + "Ab3dE" * 8),
        ("xAI API key", "xai-" + "Ab3dE" * 10),
        ("Notion token", "ntn_" + "Ab3dE" * 9),
        ("SendGrid API key", "SG." + "Ab3dE" * 4 + "." + "Ab3dE" * 6),
        ("Slack webhook", "https://hooks.slack.com/services/" + "T0123ABCD/B0123ABCD/" + "Ab3dE" * 5),
        ("Discord webhook", "https://discord.com/api/webhooks/123456789012345678/" + "Ab3dE" * 8),
        ("Telegram bot token", "https://api.telegram.org/bot" + "123456789:AA" + "Ab3dEfGh" * 4 + "q"),
    ],
)
def test_more_key_formats_are_found_and_masked(kind: str, text: str) -> None:
    assert kind in {hit.kind for hit in find_secrets(f"use {text} now")}
    assert text not in redact_sensitive_text(f"use {text} now")


@pytest.mark.parametrize(
    "text",
    [
        "api_key = sk-" + "x" * 30,
        "OPENAI_API_KEY=sk-your-openai-api-key-here",
        "token: xoxb-your-bot-token-here",
        "ghp_" + "x" * 36,
        "AKIA" + "IOSFODNN7EXAMPLE",
        "Bearer " + _JWT_SAMPLE,
    ],
)
def test_documentation_samples_are_not_keys(text: str) -> None:
    assert find_secrets(text) == []


@pytest.mark.parametrize(
    "line",
    [
        "secret = base64.b64encode(raw).decode()",
        "token = self.auth_token_v2",
        "api_key = load_key2('openai')",
    ],
)
def test_code_that_reads_a_secret_is_not_a_secret(line: str) -> None:
    assert find_secrets(line) == []
    assert find_secrets("password = hunter2xyz9")


def test_keys_on_a_command_line_and_in_azure_connection_strings_are_found() -> None:
    azure = "DefaultEndpointsProtocol=https;AccountName=acct;AccountKey=" + "Ab3dE7fGh9iJ" * 4 + "==;EndpointSuffix=net"

    assert {hit.kind for hit in find_secrets("run tool --api-key Ab3dE7fGh9iJk")} == {
        "key passed as a command-line flag"
    }
    assert "password or key in plain text" in {hit.kind for hit in find_secrets(azure)}


def test_pgp_and_unterminated_private_keys_are_masked() -> None:
    dashes, label = "-" * 5, "PGP " + "PRIVATE" + " KEY BLOCK"
    pgp = f"{dashes}BEGIN {label}{dashes}\n{'Ab3dE' * 50}\n{dashes}END {label}{dashes}"
    cut = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow" + "Ab3dE" * 60

    assert [hit.kind for hit in find_secrets(pgp)] == ["private key"]
    assert "Ab3dEAb3dE" not in redact_sensitive_text(f"key {cut} end")


def test_a_token_in_a_url_is_left_to_the_url_rule() -> None:
    url = "https://h.org/x?token=" + "abc123def456"

    assert find_secrets(url) == []
    assert url_credentials(url) == "'token' query parameter"


def test_numbers_inside_an_email_address_are_not_counted_twice() -> None:
    text = "contato.11-98765-4321@empresa.com.br"

    found = find_personal_data(text)

    assert [hit.kind for hit in found] == ["email address"]
    assert redact_sensitive_text(text) == found[0].sample


@pytest.mark.parametrize(
    ("text", "kind"),
    [("ligue +55 11 91234-5684 hoje", "phone number"), ("(11) 4539 5260 1815 9083", "payment card number")],
)
def test_a_number_that_reads_as_a_phone_and_a_card_is_reported_once(text: str, kind: str) -> None:
    assert [hit.kind for hit in find_personal_data(text)] == [kind]


def test_a_card_followed_by_its_expiry_is_still_found() -> None:
    text = "card 4539 5260 1815 9083 12/27"

    assert [hit.kind for hit in find_personal_data(text)] == ["payment card number"]
    assert "4539 5260 1815 9083" not in redact_sensitive_text(text)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("(415) 555-0123", "phone number"),
        ("+1 415-555-0123", "phone number"),
        ("DE44 5001 0517 5407 3249 31", "bank account number (IBAN)"),
    ],
)
def test_us_phones_and_bank_accounts_are_personal_data(text: str, kind: str) -> None:
    assert [hit.kind for hit in find_personal_data(f"call {text} today")] == [kind]
    assert text not in redact_sensitive_text(f"call {text} today")


@pytest.mark.parametrize(("url", "host"), [("http://mcp-server:8000/sse", "mcp-server"), ("http://a\x00b/x", "")])
def test_bare_host_names_are_internal_and_odd_hosts_do_not_raise(url: str, host: str) -> None:
    assert internal_host(url) == host


def test_repeated_key_headers_are_scanned_in_linear_time() -> None:
    text = ("-----BEGIN RSA " + "PRIVATE KEY-----\n") * 6000

    start = perf_counter()
    find_secrets(text[:200_000])
    redact_sensitive_text(text[:200_000])

    assert perf_counter() - start < 2


def test_a_huge_url_full_of_secret_parameters_is_redacted_in_linear_time() -> None:
    url = "https://h.org/x?" + "&".join(f"token=Ab3dE{index}fGh9" for index in range(15_000))

    start = perf_counter()
    redacted = redact_sensitive_text(url)

    assert perf_counter() - start < 2
    assert "fGh9" not in redacted


@pytest.mark.parametrize("text", ["SSN 123-45-6789", "IBAN DE89 3704 0044 0532 0130 00", "SSN 078-05-1120"])
def test_textbook_example_numbers_are_not_personal_data(text: str) -> None:
    assert find_personal_data(text) == []


def test_personal_data_in_a_url_query_is_found_and_masked() -> None:
    text = "see https://crm.example.org/customers?email=maria.souza@gmail.com&cpf=52998224725 now"

    assert sorted(hit.kind for hit in find_personal_data(text)) == ["CPF", "email address"]
    assert "maria.souza" not in redact_sensitive_text(text)
    assert "52998224725" not in redact_sensitive_text(text)


@pytest.mark.parametrize(
    ("url", "password"),
    [
        ("postgresql://admin:" + "Xy[9kL2m7Qp@db:5432/app", "Xy[9kL2m7Qp"),
        ("postgresql://app:" + "S3cr/et9pw@db/app", "S3cr/et9pw"),
    ],
)
def test_passwords_the_standard_parser_cannot_read_are_still_found(url: str, password: str) -> None:
    assert url_credentials(url) == "user and password in the URL"
    assert password not in redact_sensitive_text(url)


def test_a_port_followed_by_an_at_sign_in_the_path_is_not_a_password() -> None:
    assert url_credentials("https://medium.com:443/@writer") == ""


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("Pinecone API key", "pcsk_" + "Ab3dE" * 9),
        ("Perplexity API key", "pplx-" + "Ab3dE" * 9),
        ("Firecrawl API key", "fc-" + "0123456789abcdef" * 2),
        ("LangSmith API key", "lsv2_pt_" + "0123456789abcdef" * 2 + "_" + "0123456789"),
        ("Supabase token", "sbp_" + "0123456789abcdef" * 2 + "01234567"),
        ("Databricks token", "dapi" + "0123456789abcdef" * 2),
        ("Replicate API token", "r8_" + "Ab3dE" * 7 + "Ab"),
        ("npm token", "npm_" + "Ab3dEf" * 6),
        ("Docker Hub token", "dckr_pat_" + "Ab3dE" * 6),
        ("HashiCorp Vault token", "hvs." + "Ab3dE" * 6),
    ],
)
def test_keys_of_more_services_are_found(kind: str, text: str) -> None:
    assert kind in {hit.kind for hit in find_secrets(f"use {text} now")}


def _hex(count: int) -> str:
    return ("0123456789abcdef" * 8)[:count]


def _mixed(count: int) -> str:
    return ("Ab3dEf7Gh9" * 8)[:count]


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("Google OAuth client secret", "GOCSPX-" + _mixed(28)),
        ("Slack app token", "xapp-1-A0B1C2D3E4-1234567890-" + _hex(32)),
        ("Stripe webhook secret", "whsec_" + _mixed(30)),
        ("Stripe test key", "sk_" + "test_" + _mixed(24)),
        ("Notion integration secret", "secret_" + _mixed(43)),
        ("ElevenLabs API key", "sk_" + _hex(48)),
        ("Discord bot token", "M" + _mixed(24) + "." + "Gh7Ij9" + "." + _mixed(30)),
        ("Airtable token", "pat" + _mixed(14) + "." + _hex(64)),
        ("Linear API key", "lin_api_" + _mixed(40)),
        ("Shopify token", "shpat_" + _hex(32)),
        ("PyPI token", "pypi-" + "AgEIcHlwaS5vcmc" + _mixed(60)),
        ("DigitalOcean token", "dop_v1_" + _hex(64)),
        ("Grafana token", "glsa_" + _mixed(32) + "_" + _hex(8)),
        ("Sentry token", "sntrys_" + _mixed(60)),
        ("Mailgun API key", "key-" + _hex(32)),
        ("Azure client secret", "Ab3" + "8Q~" + _mixed(34)),
        ("Microsoft Teams webhook", "https://contoso.webhook.office.com/webhookb2/" + _hex(36) + "@" + _hex(36)),
        ("Zapier webhook", "https://hooks.zapier.com/hooks/catch/1234567/" + _hex(7)),
    ],
)
def test_keys_found_in_the_last_sweep_are_named_and_masked(kind: str, text: str) -> None:
    assert kind in {hit.kind for hit in find_secrets(f"use {text} now")}
    assert text not in redact_sensitive_text(f"use {text} now")


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("curl -u admin:" + "S3cr3t-pass" + " https://api.acme.io/v1", True),
        ("curl https://api.acme.io/v1 --user admin:" + "S3cr3t-pass", True),
        ("docker run -u 1000:1000 my-image", False),
        ("kubectl exec -u deploy:" + "S3cr3t-pass" + " pod", False),
        ("curl -u admin:admin https://api.acme.io", False),
        ("curl -u admin:12345678 https://api.acme.io", False),
        ("curl -u admin:your-password https://api.acme.io", False),
    ],
)
def test_only_curl_logins_with_a_real_password_are_found(line: str, *, found: bool) -> None:
    hits = [hit for hit in find_secrets(line) if hit.kind == "user and password in a curl command"]

    assert bool(hits) is found
    if found:
        assert "S3cr3t-pass" not in redact_sensitive_text(line)


@pytest.mark.parametrize("password", ["pass", "pwd", "yourpassword", "mypassword", "example-pw"])
def test_placeholder_passwords_in_a_url_are_not_credentials(password: str) -> None:
    assert url_credentials(f"postgresql://admin:{password}@db.acme.io/app") == ""


def test_signed_cloud_urls_carry_a_credential_and_it_is_hidden() -> None:
    url = "https://bucket.s3.amazonaws.com/report.pdf?X-Amz-Credential=AKIA%2F20261217&X-Amz-Signature=" + _hex(64)

    assert url_credentials(url) == "'x-amz-signature' query parameter"
    assert _hex(64) not in redact_sensitive_text(url)


def test_personal_data_behind_percent_encoding_is_found_and_hidden() -> None:
    url = "https://crm.acme.io/lookup?email=maria.souza%40gmail.com&page=2"

    assert "email address" in {found.kind for found in find_personal_data(url)}
    assert "maria.souza" not in redact_sensitive_text(url)


@pytest.mark.parametrize(
    "text",
    [
        "CPF 123.456.789-09",
        "CPF 111.444.777-35",
        "card 4000 0000 0000 0002",
        "card 4000 0025 0000 3155",
        "card 5200 8282 8282 8210",
        "IBAN NL91 ABNA 0417 1643 00",
        "IBAN FR14 2004 1010 0505 0001 3M02 606",
    ],
)
def test_documented_test_numbers_are_not_personal_data(text: str) -> None:
    assert find_personal_data(text) == []


@pytest.mark.parametrize(
    "line",
    [
        "curl -X POST https://api.acme.io/v1 \\\n  -u admin:" + "S3cr3t-pass",
        "curl -uadmin:" + "S3cr3t-pass" + " https://api.acme.io/v1",
        "curl --user=admin:" + "S3cr3t-pass" + " https://api.acme.io/v1",
    ],
)
def test_curl_logins_on_continued_lines_or_glued_to_the_flag_are_found(line: str) -> None:
    assert "user and password in a curl command" in {hit.kind for hit in find_secrets(line)}
    assert "S3cr3t-pass" not in redact_sensitive_text(line)


@pytest.mark.parametrize("password", ["changeme", "password", "secret", "pass"])
def test_curl_logins_with_a_placeholder_password_are_left_alone(password: str) -> None:
    line = f"curl -u elastic:{password} https://search.acme.io"

    assert find_secrets(line) == []
    assert redact_sensitive_text(line) == line


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("Meta access token", "EAA" + _mixed(80) + _mixed(20)),
        (
            "HubSpot private app token",
            "pat-na1-" + _hex(8) + "-" + _hex(4) + "-" + _hex(4) + "-" + _hex(4) + "-" + _hex(12),
        ),
        ("Apify API token", "apify_api_" + _mixed(36)),
        ("Google OAuth access token", "ya29." + _mixed(40)),
    ],
)
def test_tokens_of_more_platforms_are_found(kind: str, text: str) -> None:
    assert kind in {hit.kind for hit in find_secrets(f"use {text} now")}


@pytest.mark.parametrize("name", ["SECRET_KEY", "LANGFLOW_SECRET_KEY", "PGPASSWORD"])
def test_keys_assigned_under_more_names_are_found(name: str) -> None:
    assert find_secrets(f"{name}=" + _mixed(24))


@pytest.mark.parametrize("parameter", ["api-key", "x-api-key", "access_key"])
def test_more_query_parameters_carry_a_credential(parameter: str) -> None:
    assert url_credentials(f"https://api.acme.io/v1?{parameter}=" + _mixed(32)) == f"'{parameter}' query parameter"


@pytest.mark.parametrize(
    "url",
    [
        "https://crm.acme.io/users/maria.souza%40gmail.com/orders",
        "https://crm.acme.io/p?x=1#cpf%3D529.982.247-25",
        "https://crm.acme.io/find?maria.souza%40gmail.com",
    ],
)
def test_percent_encoded_personal_data_anywhere_after_the_host_is_found_and_hidden(url: str) -> None:
    assert find_personal_data(url)
    hidden = redact_sensitive_text(url)
    assert "maria.souza" not in hidden
    assert "529.982" not in hidden


def test_a_url_with_both_plain_and_encoded_text_counts_each_address_once() -> None:
    emails = " ".join(f"user{n}@acme.io" for n in range(5))

    assert len(find_personal_data(f"https://crm.acme.io/q?note=hello%20there {emails}")) == 5


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Answer in 100 2000-3000 words", False),
        ("Embedding sizes: 768 1536 3072", False),
        ("Call (11) 98765-4321 today", True),
        ("Call 11 98765-4321 today", True),
        ("WhatsApp +5511987654321", True),
    ],
)
def test_phones_need_an_area_code_set_off_or_a_country_code(text: str, *, found: bool) -> None:
    assert any(item.kind == "phone number" for item in find_personal_data(text)) is found


def test_a_key_cut_by_the_read_limit_is_not_half_shown() -> None:
    from lfx.mcp.flow_scan.masking import Masker

    token = "ghp_" + _mixed(36)
    head = "postgresql://admin:" + "Zq8" * 293 + "@db.acme.io/app "
    name = head + "x" * (970 - len(head)) + " " + token

    assert token[4:24] not in Masker().text(name)


def test_an_address_both_plain_and_encoded_in_one_piece_counts_once() -> None:
    found = find_personal_data("https://crm.acme.io/q?to=joana.lima@empresa.com.br%20")

    assert [item.kind for item in found] == ["email address"]
