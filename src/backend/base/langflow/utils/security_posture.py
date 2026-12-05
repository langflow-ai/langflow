"""Startup security-posture warnings for high-impact configurations.

These helpers inspect the resolved settings and return an operator-facing warning
string (or ``None``) so they can be unit-tested without booting the app. The
lifespan logs whatever they return.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from cryptography.hazmat.primitives.serialization import load_pem_public_key
from lfx.log.logger import logger
from lfx.services.settings.constants import RSA_KEY_BITS

# Kept as a module constant so tests can assert the exact remediation guidance
# without pinning the full sentence.
CUSTOM_COMPONENT_EXECUTION_WARNING = (
    "SECURITY: Langflow is running in multi-user mode (LANGFLOW_AUTO_LOGIN=false) with "
    "custom components enabled for every user (LANGFLOW_ALLOW_CUSTOM_COMPONENTS=true, "
    "LANGFLOW_CUSTOM_COMPONENT_ADMIN_ONLY=false). Component code is executed on the server "
    "at flow-build time, so any active non-admin user can run arbitrary code on this host. "
    "Restrict this by setting LANGFLOW_CUSTOM_COMPONENT_ADMIN_ONLY=true (only admins may "
    "author component code) or LANGFLOW_ALLOW_CUSTOM_COMPONENTS=false (only built-in server "
    "components run). LANGFLOW_SANDBOX_BACKEND does not substitute for either lockdown: it "
    "isolates the Python Interpreter and legacy Python REPL components, not custom-component "
    "code, which is compiled and executed in the server process. "
    "See https://docs.langflow.org/deployment-block-custom-components#multi-user-code-execution"
)


def custom_component_execution_warning(settings_service: Any) -> str | None:
    """Return a warning when every regular user can execute arbitrary component code.

    The warning fires only when *all three* hold, i.e. the deployment is genuinely
    exposed rather than merely using the feature:

    * ``AUTO_LOGIN`` is disabled — multi-user mode, so non-admin accounts exist and the
      single-superuser development posture does not apply;
    * ``allow_custom_components`` is enabled — stored component code is ``exec()``d at build;
    * ``custom_component_admin_only`` is disabled — regular editors, not just admins, may
      author that code.

    Returns ``None`` (no warning) for the single-user default (``AUTO_LOGIN=true``) and for
    any deployment that has already applied one of the two lockdowns. Missing attributes are
    read with the same defaults the settings models declare, so a partial/mock settings object
    never raises here.
    """
    auth_settings = getattr(settings_service, "auth_settings", None)
    settings = getattr(settings_service, "settings", None)
    if auth_settings is None or settings is None:
        return None

    auto_login = getattr(auth_settings, "AUTO_LOGIN", True)
    allow_custom_components = getattr(settings, "allow_custom_components", True)
    admin_only = getattr(settings, "custom_component_admin_only", False)

    if auto_login or not allow_custom_components or admin_only:
        return None

    return CUSTOM_COMPONENT_EXECUTION_WARNING


def rsa_session_signing_warning(settings_service: Any) -> str | None:
    auth_settings = settings_service.auth_settings
    algorithm = auth_settings.ALGORITHM
    if not algorithm.is_asymmetric():
        return None

    warning = (
        f"SECURITY: LANGFLOW_ALGORITHM={algorithm.value} signs session tokens with RSA, which is not "
        "quantum-resistant. Use HS256 (the default) unless a service outside Langflow verifies "
        "Langflow's tokens. Switching algorithm logs every user out once."
    )
    key_bits = load_pem_public_key(auth_settings.PUBLIC_KEY.encode()).key_size
    if key_bits < RSA_KEY_BITS:
        warning += (
            f" The RSA key in use is {key_bits} bits. To replace it with a {RSA_KEY_BITS}-bit key, run "
            f"`openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:{RSA_KEY_BITS} -out private_key.pem`, "
            "then set LANGFLOW_PRIVATE_KEY to its contents, or put the file in the config directory if "
            "LANGFLOW_PRIVATE_KEY is unset. Restart every replica with the new key at once and give its "
            "public key to every service that verifies Langflow's tokens. Replacing the key logs every "
            "user out once."
        )
    return warning


_POSTURE_CHECKS = (custom_component_execution_warning, rsa_session_signing_warning)


async def log_security_posture(settings_service: Any) -> None:
    """Log each security-posture warning that applies, without ever raising.

    Called from the app lifespan, where an exception would abort startup. The likeliest
    failure here is the log sink itself (closed stream, full disk), which would fail the
    fallback debug log too, so that fallback is suppressed as well.
    """
    for check in _POSTURE_CHECKS:
        try:
            warning = check(settings_service)
            if warning:
                await logger.awarning(warning)
        except Exception as exc:  # noqa: BLE001 — never block startup on a posture log
            with suppress(Exception):
                await logger.adebug(f"Security-posture check {check.__name__} skipped: {exc}")
