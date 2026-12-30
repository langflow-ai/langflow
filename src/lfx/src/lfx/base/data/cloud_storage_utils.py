"""Shared utilities for cloud storage operations (AWS S3 and Google Drive).

This module provides common functionality used by both read and write file components
to avoid code duplication.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

from lfx.utils.secrets import secret_value_to_str
from lfx.utils.ssrf_protection import (
    SSRFProtectionError,
    is_connector_ssrf_validation_enabled,
    is_host_allowed,
    is_ssrf_protection_enabled,
    validate_connector_url_for_ssrf,
)

_ALLOWED_GOOGLE_TOKEN_HOSTS = frozenset(
    {
        "oauth2.googleapis.com",
        "accounts.google.com",
        "www.googleapis.com",
    }
)
_DEFAULT_GOOGLE_UNIVERSE_DOMAIN = "googleapis.com"


def validate_aws_credentials(component: Any) -> None:
    """Validate that required AWS S3 credentials are present.

    Args:
        component: Component instance with AWS credential attributes

    Raises:
        ValueError: If any required credential is missing
    """
    if not getattr(component, "aws_access_key_id", None):
        msg = "AWS Access Key ID is required for S3 storage"
        raise ValueError(msg)
    if not getattr(component, "aws_secret_access_key", None):
        msg = "AWS Secret Key is required for S3 storage"
        raise ValueError(msg)
    if not getattr(component, "bucket_name", None):
        msg = "S3 Bucket Name is required for S3 storage"
        raise ValueError(msg)


def create_s3_client(component: Any):
    """Create and return a configured boto3 S3 client.

    Args:
        component: Component instance with AWS credential attributes

    Returns:
        boto3 S3 client instance

    Raises:
        ImportError: If boto3 is not installed
    """
    try:
        import boto3
    except ImportError as e:
        msg = "boto3 is not installed. Please install it using `uv pip install boto3`."
        raise ImportError(msg) from e

    client_config = {
        "aws_access_key_id": component.aws_access_key_id,
        "aws_secret_access_key": component.aws_secret_access_key,
    }

    if hasattr(component, "aws_region") and component.aws_region:
        client_config["region_name"] = component.aws_region

    return boto3.client("s3", **client_config)


# Successful json.loads passes, including the first. The extra passes run only while the
# result is still a string, which is what unwraps a double-encoded key.
_MAX_JSON_DECODE_PASSES = 3


def _parse_error_message(detail: str) -> str:
    """Build the user-facing ValueError message for a key that could not be parsed."""
    return (
        f"Unable to parse service account key JSON: {detail}. "
        "Please ensure you've copied the entire JSON content from your service account key file. "
        "The JSON should start with '{' and contain fields like 'type', 'project_id', 'private_key', etc."
    )


def parse_google_service_account_key(service_account_key: Any) -> dict:
    """Parse a Google service account JSON key, tolerating common paste damage.

    Handles control characters, surrounding whitespace, and keys that have been
    JSON-encoded more than once.

    Args:
        service_account_key: Service account JSON key as string

    Returns:
        dict: Parsed service account credentials

    Raises:
        ValueError: If the key is not valid JSON, or does not decode to a JSON object
    """
    # json.loads already skips JSON whitespace, but a pasted key can carry padding the
    # scanner rejects, such as a non-breaking space. strict=False allows the control
    # characters that survive a copied private_key.
    key_text = (secret_value_to_str(service_account_key) or "").strip()

    try:
        decoded: Any = json.loads(key_text, strict=False)
    except json.JSONDecodeError:
        # Some single-line secrets escape formatting newlines outside JSON strings.
        # Preserve that repair fallback, but leave successfully parsed JSON untouched.
        try:
            decoded = json.loads(key_text.replace("\\n", "\n"), strict=False)
        except json.JSONDecodeError as e:
            msg = _parse_error_message(str(e))
            raise ValueError(msg) from e

    # Secret and configuration pipelines sometimes JSON-encode the credential object a
    # second time, so a successful decode can still yield the object as text.
    inner_error: json.JSONDecodeError | None = None
    for _ in range(_MAX_JSON_DECODE_PASSES - 1):
        if not isinstance(decoded, str):
            break
        try:
            decoded = json.loads(decoded, strict=False)
        except json.JSONDecodeError as e:
            # The inner text is not JSON, so this is the final value. Keep the error:
            # it carries the position of the real syntax problem.
            inner_error = e
            break

    if isinstance(decoded, dict):
        return decoded

    detail = f"expected a JSON object, got {type(decoded).__name__}"
    if inner_error is not None:
        detail = f"{detail}; inner layer: {inner_error!s}"
    msg = _parse_error_message(detail)
    raise ValueError(msg)


def validate_google_service_account_info(credentials_dict: dict[str, Any]) -> None:
    """Validate service account endpoints before constructing Google credentials.

    Prevents attacker-supplied ``token_uri`` or ``universe_domain`` values from steering
    OAuth token exchanges or Google API calls to arbitrary or internal hosts.
    """
    if not is_connector_ssrf_validation_enabled() or not is_ssrf_protection_enabled():
        return

    if "token_uri" in credentials_dict:
        token_uri = credentials_dict["token_uri"]
        if not isinstance(token_uri, str) or not token_uri or any(char.isspace() for char in token_uri):
            msg = "Service account token_uri must be a non-empty https URL."
            raise SSRFProtectionError(msg)

        parsed = urlparse(token_uri)
        try:
            _ = parsed.port
        except ValueError as e:
            msg = "Service account token_uri contains an invalid port."
            raise SSRFProtectionError(msg) from e

        if parsed.scheme.lower() != "https" or not parsed.hostname:
            msg = "Service account token_uri must be an https URL with a valid hostname."
            raise SSRFProtectionError(msg)

        if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
            msg = "Service account token_uri must not contain userinfo."
            raise SSRFProtectionError(msg)

        hostname = parsed.hostname.lower()
        if hostname not in _ALLOWED_GOOGLE_TOKEN_HOSTS and not is_host_allowed(hostname):
            msg = (
                f"Service account token_uri host '{hostname}' is not permitted. "
                "Use an official Google OAuth host or add it to LANGFLOW_SSRF_ALLOWED_HOSTS."
            )
            raise SSRFProtectionError(msg)

        validate_connector_url_for_ssrf(token_uri)

    universe_domain = credentials_dict.get("universe_domain")
    if universe_domain is not None:
        if (
            not isinstance(universe_domain, str)
            or not universe_domain
            or any(char.isspace() or char in "/?#@\\:" for char in universe_domain)
        ):
            msg = "Service account universe_domain must be a valid hostname."
            raise SSRFProtectionError(msg)
        domain = universe_domain.lower()
        if domain != _DEFAULT_GOOGLE_UNIVERSE_DOMAIN and not is_host_allowed(domain):
            msg = (
                f"Service account universe_domain '{domain}' is not permitted. "
                "Use 'googleapis.com' or add it to LANGFLOW_SSRF_ALLOWED_HOSTS."
            )
            raise SSRFProtectionError(msg)


def _create_ssrf_guarded_http() -> Any:
    """Create an ``httplib2.Http`` transport that validates every URI and never follows redirects."""
    import socket

    import httplib2

    class _SSRFGuardedHttp(httplib2.Http):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.follow_redirects = False
            self.follow_all_redirects = False

        def request(
            self,
            uri: str,
            method: str = "GET",
            body: Any = None,
            headers: Any = None,
            redirections: int = 0,  # noqa: ARG002 - redirects are always disabled
            connection_type: Any = None,
        ) -> Any:
            self.follow_redirects = False
            self.follow_all_redirects = False
            validate_connector_url_for_ssrf(uri)
            return super().request(
                uri,
                method=method,
                body=body,
                headers=headers,
                redirections=0,
                connection_type=connection_type,
            )

    # Match googleapiclient.http.build_http(): use the process socket timeout, or 60s when unset.
    timeout = socket.getdefaulttimeout()
    return _SSRFGuardedHttp(timeout=60 if timeout is None else timeout)


def build_google_api_service(service_name: str, version: str, credentials: Any) -> Any:
    """Build a Google API client whose requests and token refreshes enforce SSRF checks."""
    try:
        import google_auth_httplib2
        from googleapiclient.discovery import build
    except ImportError as e:
        msg = "Google API client libraries are not installed. Please install them."
        raise ImportError(msg) from e

    # Pass only http= (googleapiclient rejects passing both credentials= and http=).
    # AuthorizedHttp backs credentials.refresh with the same guarded httplib2 transport.
    authorized_http = google_auth_httplib2.AuthorizedHttp(credentials, http=_create_ssrf_guarded_http())
    return build(service_name, version, http=authorized_http)


def create_google_drive_service(service_account_key: str, scopes: list[str], *, return_credentials: bool = False):
    """Create and return a configured Google Drive API service.

    Args:
        service_account_key: Service account JSON key as string
        scopes: List of Google API scopes to request
        return_credentials: If True, return both service and credentials as tuple

    Returns:
        Google Drive API service instance, or tuple of (service, credentials) if return_credentials=True

    Raises:
        ImportError: If Google API client libraries are not installed
        ValueError: If credentials cannot be parsed or fail validation
    """
    try:
        from google.oauth2 import service_account
    except ImportError as e:
        msg = "Google API client libraries are not installed. Please install them."
        raise ImportError(msg) from e

    credentials_dict = parse_google_service_account_key(service_account_key)
    validate_google_service_account_info(credentials_dict)

    credentials = service_account.Credentials.from_service_account_info(credentials_dict, scopes=scopes)
    service = build_google_api_service("drive", "v3", credentials)

    if return_credentials:
        return service, credentials
    return service
