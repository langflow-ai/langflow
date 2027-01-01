"""Fixed-origin Graph transport and operator-owned WhatsApp account binding."""

from __future__ import annotations

import contextlib
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Protocol

import httpx
from lfx.integrations.errors import (
    AuthExpiredError,
    ConnectionNotAuthorizedError,
    IntegrationError,
    InvalidRequestError,
    ProviderUnavailableError,
    RateLimitedError,
)

from lfx_whatsapp import _messages
from lfx_whatsapp._messages import (
    INVALID_ASSET_ID_MESSAGE,
    MISSING_TEMPLATE_MESSAGE,
    PHONE_MEMBERSHIP_HINT,
    SERVER_CONFIGURATION_HINT,
    SYSTEM_USER_HINT,
)

PUBLIC_ERROR_MESSAGES = _messages.PUBLIC_ERROR_MESSAGES

if TYPE_CHECKING:
    from lfx.integrations.models import ResolvedCredential

ORIGIN = "https://graph.facebook.com"
SCOPES = ("whatsapp_business_management", "whatsapp_business_messaging")
_ID = re.compile(r"[1-9][0-9]{0,30}\Z")
_TOKEN = re.compile(r"EAA[A-Za-z0-9_-]{20,}")


MAX_TOKEN = 8192
TOKEN_EXPIRED_CODE = 190
MAX_TIMESTAMP = 253402300799
MAX_CURSOR = 2048
MAX_TEMPLATE_PAGES = 100
TEMPLATE_PAGE_SIZE = 100
MAX_TEMPLATE_PARAMETERS = 100
TEMPLATE_NOT_FOUND_CODE = 132001
MAX_TEMPLATE_BODY = 16384
_TEMPLATE_NAME = re.compile(r"[a-z0-9_]{1,512}\Z")
_TEMPLATE_LANGUAGE = re.compile(r"[a-z]{2,3}(?:_[A-Z]{2})?\Z")


@dataclass(frozen=True)
class ApprovedTemplate:
    name: str
    language: str
    body_parameters: int | None


def _body_parameter_count(components: Any) -> int | None:
    if not isinstance(components, list) or any(not isinstance(item, dict) for item in components):
        raise ProviderUnavailableError(provider="whatsapp")
    bodies = [item for item in components if item.get("type") == "BODY"]
    if len(bodies) != 1:
        return None
    text = bodies[0].get("text")
    if not isinstance(text, str) or len(text) > MAX_TEMPLATE_BODY:
        raise ProviderUnavailableError(provider="whatsapp")
    placeholders = re.findall(r"{{\s*([^{}]+?)\s*}}", text)
    if any(not re.fullmatch(r"[1-9][0-9]{0,2}", value) for value in placeholders):
        return None
    positions = {int(value) for value in placeholders}
    if len(positions) > MAX_TEMPLATE_PARAMETERS or positions != set(range(1, len(positions) + 1)):
        return None
    return len(positions)


def identifier(value: Any) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(INVALID_ASSET_ID_MESSAGE)
    return value


@dataclass(frozen=True)
class Settings:
    app_id: str
    waba_id: str
    phone_id: str
    version: str
    app_secret: str = field(repr=False)

    @property
    def tenant(self) -> str:
        return f"{self.app_id}:{self.waba_id}"


def settings() -> Settings:
    """Read server configuration, never an asset URL from the canvas."""
    try:
        app = identifier(os.environ.get("LANGFLOW_WHATSAPP_APP_ID"))
        waba = identifier(os.environ.get("LANGFLOW_WHATSAPP_WABA_ID"))
        phone = identifier(os.environ.get("LANGFLOW_WHATSAPP_PHONE_ID"))
        version = os.environ.get("LANGFLOW_WHATSAPP_GRAPH_VERSION", "")
        secret = os.environ.get("LANGFLOW_WHATSAPP_APP_SECRET", "")
        if not re.fullmatch(r"v[1-9][0-9]{0,2}\.0", version) or not re.fullmatch(r"[A-Fa-f0-9]{32}", secret):
            raise ValueError
    except ValueError:
        raise InvalidRequestError(SERVER_CONFIGURATION_HINT, provider="whatsapp") from None
    return Settings(app, waba, phone, version, secret)


def redact(value: Any, *secrets: str) -> Any:
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[redacted]")
        return _TOKEN.sub("[redacted]", value)
    if isinstance(value, dict):
        return {key: redact(item, *secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, *secrets) for item in value]
    return value


class _CredentialReader(Protocol):
    async def get_credential(self) -> ResolvedCredential: ...


class WhatsAppClient:
    """Keep token-debug URLs below HTTP request logging and never retry sends."""

    def __init__(self, lease: _CredentialReader, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.lease = lease
        self.config = settings()
        self.transport = transport if transport is not None else httpx.AsyncHTTPTransport(retries=0)

    async def __aenter__(self):
        await self.transport.__aenter__()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.transport.__aexit__(*args)

    async def _token_rejected(self, token: str) -> AuthExpiredError:
        """Record a token Meta rejected on the saved connection and return the error to raise.

        A pasted token cannot refresh, so the connection is marked expired and the
        rejected request is never sent again. The report names the token the
        request used, so a token the owner saved meanwhile is left alone.
        """
        rejection = AuthExpiredError(provider="whatsapp")
        report = getattr(self.lease, "get_token_after_auth_error", None)
        if report is not None:
            with contextlib.suppress(IntegrationError):
                await report(rejection, rejected_token=token)
        return rejection

    async def request(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> dict:
        return (await self._send(method, path, params=params, body=body))[0]

    async def _send(
        self, method: str, path: str, *, params: dict | None = None, body: dict | None = None
    ) -> tuple[dict, str]:
        """Send one Graph request and return its result with the saved token it used."""
        allowed = {
            "debug_token",
            f"{self.config.waba_id}/phone_numbers",
            f"{self.config.waba_id}/message_templates",
            f"{self.config.waba_id}/subscribed_apps",
            f"{self.config.phone_id}/messages",
        }
        if path not in allowed or method not in {"GET", "POST"}:
            msg = "Unsupported WhatsApp operation."
            raise InvalidRequestError(msg, provider="whatsapp")
        credential = await self.lease.get_credential()
        if credential.provider != "whatsapp" or credential.identity != "service":
            raise ConnectionNotAuthorizedError(provider="whatsapp")
        token = credential.access_token.get_secret_value()
        if not token or len(token) > MAX_TOKEN or any(character.isspace() for character in token):
            raise ConnectionNotAuthorizedError(provider="whatsapp")
        if credential.account is not None and (
            credential.account.id != self.config.phone_id or credential.account.tenant_id != self.config.tenant
        ):
            raise ConnectionNotAuthorizedError(provider="whatsapp")
        headers = {"Authorization": f"Bearer {token}"}
        if path == "debug_token":
            headers = {"Authorization": f"Bearer {self.config.app_id}|{self.config.app_secret}"}
            params = {"input_token": token}
        request = httpx.Request(
            method,
            f"{ORIGIN}/{self.config.version}/{path}",
            params=params,
            json=body,
            headers=headers,
            extensions={"timeout": dict.fromkeys(("connect", "read", "write", "pool"), 20.0)},
        )
        try:
            response = await self.transport.handle_async_request(request)
            try:
                await response.aread()
                result = response.json()
                status = response.status_code
            finally:
                await response.aclose()
        except (httpx.HTTPError, ValueError, TypeError):
            raise ProviderUnavailableError(provider="whatsapp") from None
        if not isinstance(result, dict):
            raise ProviderUnavailableError(provider="whatsapp")
        error = result.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        code = code if type(code) is int else None
        if status == httpx.codes.UNAUTHORIZED or code == TOKEN_EXPIRED_CODE:
            if path == "debug_token":
                # The app credential signs this call, so the rejection points at the
                # server's app settings and says nothing about the saved token.
                raise InvalidRequestError(SERVER_CONFIGURATION_HINT, provider="whatsapp")
            raise await self._token_rejected(token)
        if status == httpx.codes.TOO_MANY_REQUESTS or code in {4, 17, 32, 613, 130429, 131056}:
            raise RateLimitedError(provider="whatsapp")
        if status >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise ProviderUnavailableError(provider="whatsapp", http_status=status)
        if status == httpx.codes.FORBIDDEN or code in {10, 200}:
            raise ConnectionNotAuthorizedError(provider="whatsapp", reason="provider")
        if code == TEMPLATE_NOT_FOUND_CODE:
            raise InvalidRequestError(
                MISSING_TEMPLATE_MESSAGE,
                provider="whatsapp",
                hint="Refresh approved templates and choose the matching template language.",
            )
        if status >= httpx.codes.MULTIPLE_CHOICES or error is not None:
            msg = "WhatsApp rejected the request. Check account access, recipients and message eligibility."
            raise InvalidRequestError(
                msg,
                provider="whatsapp",
                http_status=httpx.codes.BAD_REQUEST,
            )
        return result, token

    async def verify_account(self) -> tuple[frozenset[str], datetime | None]:
        """Prove the app, permission grant, expiry and WABA phone membership."""
        result, token = await self._send("GET", "debug_token")
        debug = result.get("data")
        if isinstance(debug, dict) and debug.get("is_valid") is False:
            invalid = debug.get("error")
            if isinstance(invalid, dict) and invalid.get("code") == TOKEN_EXPIRED_CODE:
                raise await self._token_rejected(token)
        if (
            not isinstance(debug, dict)
            or debug.get("is_valid") is not True
            or debug.get("type") != "SYSTEM_USER"
            or debug.get("app_id") != self.config.app_id
            or "expires_at" not in debug
            or not isinstance(debug.get("scopes"), list)
            or any(not isinstance(scope, str) for scope in debug["scopes"])
            or not set(SCOPES) <= set(debug["scopes"])
        ):
            raise ConnectionNotAuthorizedError(provider="whatsapp", hint=SYSTEM_USER_HINT)
        expirations = []
        for field_name in ("expires_at", "data_access_expires_at"):
            value = debug.get(field_name, 0)
            if type(value) is not int or value < 0 or value > MAX_TIMESTAMP:
                raise ConnectionNotAuthorizedError(provider="whatsapp")
            if value:
                if value <= time.time() + 60:
                    raise await self._token_rejected(token)
                expirations.append(datetime.fromtimestamp(value, timezone.utc))
        after = None
        seen = set()
        found = False
        for _ in range(100):
            params = {"fields": "id", "limit": 100}
            if after is not None:
                params["after"] = after
            page = await self.request("GET", f"{self.config.waba_id}/phone_numbers", params=params)
            rows = page.get("data")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ProviderUnavailableError(provider="whatsapp")
            found = found or any(row.get("id") == self.config.phone_id for row in rows)
            paging = page.get("paging", {})
            if not isinstance(paging, dict):
                raise ProviderUnavailableError(provider="whatsapp")
            if not paging.get("next"):
                break
            cursors = paging.get("cursors")
            after = cursors.get("after") if isinstance(cursors, dict) else None
            if not isinstance(after, str) or not after or len(after) > MAX_CURSOR or after in seen:
                raise ProviderUnavailableError(provider="whatsapp")
            seen.add(after)
        else:
            raise ProviderUnavailableError(provider="whatsapp")
        if not found:
            raise ConnectionNotAuthorizedError(provider="whatsapp", hint=PHONE_MEMBERSHIP_HINT)
        return frozenset(SCOPES), min(expirations) if expirations else None

    async def approved_templates(self) -> list[ApprovedTemplate]:
        """Return bounded display metadata using this connection's verified WABA."""
        await self.verify_account()
        after = None
        seen = set()
        templates: dict[tuple[str, str], ApprovedTemplate] = {}
        for _ in range(MAX_TEMPLATE_PAGES):
            params = {
                "fields": "name,language,status,components",
                "status": '["APPROVED"]',
                "limit": TEMPLATE_PAGE_SIZE,
            }
            if after is not None:
                params["after"] = after
            page = await self.request("GET", f"{self.config.waba_id}/message_templates", params=params)
            rows = page.get("data")
            if (
                not isinstance(rows, list)
                or len(rows) > TEMPLATE_PAGE_SIZE
                or any(not isinstance(row, dict) for row in rows)
            ):
                raise ProviderUnavailableError(provider="whatsapp")
            for row in rows:
                if row.get("status") != "APPROVED":
                    continue
                name, language = row.get("name"), row.get("language")
                if (
                    not isinstance(name, str)
                    or not _TEMPLATE_NAME.fullmatch(name)
                    or not isinstance(language, str)
                    or not _TEMPLATE_LANGUAGE.fullmatch(language)
                ):
                    raise ProviderUnavailableError(provider="whatsapp")
                templates[name, language] = ApprovedTemplate(
                    name, language, _body_parameter_count(row.get("components"))
                )
            paging = page.get("paging", {})
            if not isinstance(paging, dict):
                raise ProviderUnavailableError(provider="whatsapp")
            if not paging.get("next"):
                return list(templates.values())
            cursors = paging.get("cursors")
            after = cursors.get("after") if isinstance(cursors, dict) else None
            if not isinstance(after, str) or not after or len(after) > MAX_CURSOR or after in seen:
                raise ProviderUnavailableError(provider="whatsapp")
            seen.add(after)
        raise ProviderUnavailableError(provider="whatsapp")

    async def send(self, payload: dict) -> dict:
        await self.verify_account()
        result = await self.request("POST", f"{self.config.phone_id}/messages", body=payload)
        messages = result.get("messages")
        if (
            not isinstance(messages, list)
            or len(messages) != 1
            or not isinstance(messages[0], dict)
            or not isinstance(messages[0].get("id"), str)
        ):
            raise ProviderUnavailableError(provider="whatsapp")
        return redact(
            {
                "provider": "whatsapp",
                "phone_id": self.config.phone_id,
                "waba_id": self.config.waba_id,
                "message_id": messages[0]["id"],
                "recipient": payload["to"],
                "accepted": True,
            },
            (await self.lease.get_credential()).access_token.get_secret_value(),
            self.config.app_secret,
        )
