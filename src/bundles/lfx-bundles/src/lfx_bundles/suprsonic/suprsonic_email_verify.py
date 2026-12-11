"""Verify an email address with Suprsonic."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.suprsonic.suprsonic_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    SuprsonicAPIError,
    suprsonic_request,
)


class SuprsonicEmailVerifyComponent(Component):
    """Check whether an email address takes mail through Suprsonic."""

    display_name = "Suprsonic Email Verify"
    description = (
        "Check whether an email address can receive mail with Suprsonic, and whether it is disposable, "
        "free or catch-all."
    )
    documentation = f"{DOCUMENTATION_URL}#email-verify"
    icon = "Zap"
    name = "SuprsonicEmailVerify"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Suprsonic API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="email",
            display_name="Email Address",
            info="The email address to check.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for Suprsonic to answer. A mail server can take up to half a minute.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Verification", name="verification", method="verify_email"),
    ]

    def verify_email(self) -> Data:
        """Return the verification, with its status (valid, invalid, unknown, do_not_mail) as ``text``."""
        email = str(self.email or "").strip()
        try:
            if "@" not in email:
                msg = f"Enter an email address; got {email!r}."
                raise SuprsonicAPIError(msg)
            verification = suprsonic_request(
                "/v1/emails/verify",
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                json={"email": email},
            )
        except SuprsonicAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})
        result = Data(
            text=str(verification.get("status") or ""),
            data={name: value for name, value in verification.items() if value is not None},
        )
        self.status = result
        return result
