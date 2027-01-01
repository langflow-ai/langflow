"""Tests for base/data/cloud_storage_utils.py - Google service account key parsing."""

import json
from unittest.mock import MagicMock, patch

import pytest
from lfx.base.data.cloud_storage_utils import (
    _create_ssrf_guarded_http,
    build_google_api_service,
    create_google_drive_service,
    parse_google_service_account_key,
    validate_google_service_account_info,
)
from lfx.utils.ssrf_protection import SSRFProtectionError
from pydantic import SecretStr

CREDENTIALS = {"type": "service_account", "project_id": "test-project"}


class TestParseGoogleServiceAccountKey:
    """Test parse_google_service_account_key input tolerance and its dict contract."""

    def test_single_encoded_json_object(self):
        assert parse_google_service_account_key(json.dumps(CREDENTIALS)) == CREDENTIALS

    def test_double_encoded_json_string(self):
        """A credential object JSON-encoded twice is decoded down to the object."""
        assert parse_google_service_account_key(json.dumps(json.dumps(CREDENTIALS))) == CREDENTIALS

    def test_double_encoded_with_surrounding_whitespace(self):
        padded = f"  \n{json.dumps(json.dumps(CREDENTIALS))}  \n"

        assert parse_google_service_account_key(padded) == CREDENTIALS

    def test_triple_encoded_json_string(self):
        """Three layers are within the decode bound, so they still resolve."""
        assert parse_google_service_account_key(json.dumps(json.dumps(json.dumps(CREDENTIALS)))) == CREDENTIALS

    def test_single_encoded_with_surrounding_whitespace(self):
        assert parse_google_service_account_key(f"  \n{json.dumps(CREDENTIALS)}  \n") == CREDENTIALS

    def test_non_breaking_space_padding(self):
        """The up-front strip() exists for this: json.loads rejects U+00A0 padding."""
        padded = f"\xa0{json.dumps(CREDENTIALS)}\xa0"

        assert parse_google_service_account_key(padded) == CREDENTIALS

    def test_literal_control_characters_in_private_key(self):
        """Raw newlines inside a pasted private_key must not fail the parse."""
        key = '{"type": "service_account", "private_key": "-----BEGIN KEY-----\nFAKE\n-----END KEY-----"}'

        result = parse_google_service_account_key(key)

        assert result["type"] == "service_account"
        assert "BEGIN KEY" in result["private_key"]

    def test_escaped_newlines_in_private_key(self):
        """Escaped newlines are ordinary JSON escapes and need no special handling."""
        key = '{"type": "service_account", "private_key": "-----BEGIN KEY-----\\nFAKE\\n-----END KEY-----"}'

        result = parse_google_service_account_key(key)

        assert result["type"] == "service_account"
        assert "\n" in result["private_key"]

    @pytest.mark.parametrize("wrap_key", [str, SecretStr], ids=["plain", "secret"])
    def test_escaped_formatting_newlines(self, wrap_key):
        """Single-line secrets can escape both JSON formatting and private-key newlines."""
        credentials = {
            **CREDENTIALS,
            "private_key": "-----BEGIN KEY-----\nFAKE\n-----END KEY-----\n",
        }
        key = json.dumps(credentials, indent=2).replace("\n", "\\n")

        assert parse_google_service_account_key(wrap_key(key)) == credentials

    @pytest.mark.parametrize(
        ("raw", "type_name"),
        [("42", "int"), ("[1, 2]", "list"), ("null", "NoneType"), ('"plain text"', "str")],
    )
    def test_rejects_json_that_is_not_an_object(self, raw, type_name):
        """Valid JSON that is not an object is rejected, and the error names the type."""
        with pytest.raises(ValueError, match=f"expected a JSON object, got {type_name}") as exc_info:
            parse_google_service_account_key(raw)

        # Regression guard: these inputs used to return the non-dict value, or raise
        # with an empty detail list.
        assert str(exc_info.value).count("expected a JSON object") == 1

    def test_rejects_non_json_garbage(self):
        with pytest.raises(ValueError, match="Unable to parse service account key JSON"):
            parse_google_service_account_key("not json at all")

    def test_rejects_empty_input(self):
        with pytest.raises(ValueError, match="Unable to parse service account key JSON"):
            parse_google_service_account_key("")

    def test_truncated_inner_payload_reports_the_inner_error(self):
        """A double-encoded key whose inner JSON is cut short keeps the syntax position."""
        truncated = json.dumps('{"type": "service_account", "project_id"')

        with pytest.raises(ValueError, match="inner layer") as exc_info:
            parse_google_service_account_key(truncated)

        message = str(exc_info.value)
        assert "expected a JSON object, got str" in message
        assert "line 1 column" in message
        # The inner error carries only a position, never the document itself.
        assert "service_account" not in message


class TestGoogleServiceAccountSSRFProtection:
    """Ensure service account endpoints and HTTP transports enforce connector SSRF policy."""

    @pytest.mark.parametrize(
        "token_uri",
        [
            "https://172.21.0.2/token",
            "https://127.0.0.1/token",
            "https://169.254.169.254/latest/meta-data/",
            "https://attacker.example/token",
            "http://oauth2.googleapis.com/token",
            "https://user:pass@oauth2.googleapis.com/token",  # pragma: allowlist secret
            "https://@oauth2.googleapis.com/token",
            "https:///token",
            "https://oauth2.googleapis.com:notaport/token",
            "",
        ],
    )
    def test_rejects_disallowed_or_malformed_token_uri(self, token_uri, monkeypatch):
        monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
        monkeypatch.setenv("LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED", "true")

        with pytest.raises(SSRFProtectionError):
            validate_google_service_account_info({**CREDENTIALS, "token_uri": token_uri})

    @pytest.mark.parametrize(
        "universe_domain",
        ["attacker.example", "172.21.0.2", "googleapis.com/evil", ""],
    )
    def test_rejects_disallowed_universe_domain(self, universe_domain, monkeypatch):
        monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
        monkeypatch.setenv("LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED", "true")

        with (
            patch("lfx.base.data.cloud_storage_utils.validate_connector_url_for_ssrf"),
            pytest.raises(SSRFProtectionError),
        ):
            validate_google_service_account_info(
                {
                    **CREDENTIALS,
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "universe_domain": universe_domain,
                }
            )

    @pytest.mark.parametrize(
        "token_uri",
        [
            "https://oauth2.googleapis.com/token",
            "https://accounts.google.com/o/oauth2/token",
            "https://www.googleapis.com/oauth2/v4/token",
        ],
    )
    def test_allows_official_google_token_uri(self, token_uri, monkeypatch):
        monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
        monkeypatch.setenv("LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED", "true")

        with patch("lfx.base.data.cloud_storage_utils.validate_connector_url_for_ssrf") as mock_validate:
            validate_google_service_account_info(
                {**CREDENTIALS, "token_uri": token_uri, "universe_domain": "googleapis.com"}
            )

        mock_validate.assert_called_once_with(token_uri)

    def test_create_google_drive_service_blocks_private_token_uri_before_building_credentials(self, monkeypatch):
        monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
        monkeypatch.setenv("LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED", "true")
        key = json.dumps(
            {**CREDENTIALS, "client_email": "sa@test.iam.gserviceaccount.com", "token_uri": "https://172.21.0.2/token"}
        )

        with (
            patch("google.oauth2.service_account.Credentials.from_service_account_info") as mock_from_info,
            pytest.raises(SSRFProtectionError),
        ):
            create_google_drive_service(key, scopes=["https://www.googleapis.com/auth/drive.readonly"])

        mock_from_info.assert_not_called()

    def test_guarded_http_disables_redirects_and_validates_target_uri(self, monkeypatch):
        import httplib2

        monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
        monkeypatch.setenv("LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED", "true")
        http = _create_ssrf_guarded_http()
        assert http.follow_redirects is False
        assert http.follow_all_redirects is False

        # Flip flags after construction to confirm request() still enforces zero redirects.
        http.follow_redirects = True
        http.follow_all_redirects = True

        redirect_response = httplib2.Response({"status": "303", "location": "http://172.21.0.2/secret"})
        with (
            patch("lfx.base.data.cloud_storage_utils.validate_connector_url_for_ssrf") as mock_validate,
            patch.object(httplib2.Http, "request", return_value=(redirect_response, b"")) as mock_super_request,
        ):
            resp, _content = http.request("https://oauth2.googleapis.com/token", method="POST", redirections=5)

        mock_validate.assert_called_once_with("https://oauth2.googleapis.com/token")
        assert http.follow_redirects is False
        assert http.follow_all_redirects is False
        assert mock_super_request.call_args.kwargs["redirections"] == 0
        assert resp.status == 303

        with (
            patch.object(httplib2.Http, "request") as mock_super_request,
            pytest.raises(SSRFProtectionError),
        ):
            http.request("http://172.21.0.2/secret", method="GET")

        mock_super_request.assert_not_called()

    def test_guarded_http_does_not_follow_303_redirect_in_httplib2(self, monkeypatch):
        import httplib2

        monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
        monkeypatch.setenv("LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED", "true")
        http = _create_ssrf_guarded_http()
        fake_conn = MagicMock()
        redirect_response = httplib2.Response({"status": "303", "location": "http://172.21.0.2/secret"})

        with (
            patch("lfx.base.data.cloud_storage_utils.validate_connector_url_for_ssrf") as mock_validate,
            patch.object(http, "_conn_request", return_value=(redirect_response, b"redirect")) as mock_conn_request,
        ):
            http.connections["https:oauth2.googleapis.com"] = fake_conn
            resp, content = http.request("https://oauth2.googleapis.com/token", method="POST", redirections=5)

        assert mock_validate.call_count == 1
        assert mock_conn_request.call_count == 1
        assert resp.status == 303
        assert content == b"redirect"

    @pytest.mark.parametrize(("default_timeout", "expected_timeout"), [(None, 60), (12.5, 12.5)])
    def test_guarded_http_preserves_default_socket_timeout(self, default_timeout, expected_timeout):
        with patch("socket.getdefaulttimeout", return_value=default_timeout):
            http = _create_ssrf_guarded_http()

        assert http.timeout == expected_timeout
        assert http.follow_redirects is False
        assert http.follow_all_redirects is False

    def test_build_google_api_service_uses_authorized_guarded_http(self):
        creds = MagicMock()
        sentinel_service = object()

        with (
            patch("google_auth_httplib2.AuthorizedHttp") as mock_auth_http,
            patch("googleapiclient.discovery.build", return_value=sentinel_service) as mock_build,
        ):
            result = build_google_api_service("slides", "v1", creds)

        assert result is sentinel_service
        auth_args, auth_kwargs = mock_auth_http.call_args
        assert auth_args == (creds,)
        guarded_http = auth_kwargs["http"]
        assert guarded_http.follow_redirects is False
        assert guarded_http.follow_all_redirects is False
        mock_build.assert_called_once_with("slides", "v1", http=mock_auth_http.return_value)
        assert "credentials" not in mock_build.call_args.kwargs
