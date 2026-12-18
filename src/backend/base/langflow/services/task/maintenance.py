"""Bind a worker's repair exception to a server-signed task identity."""

from __future__ import annotations

import hashlib
import hmac
import json
from uuid import UUID

from langflow.api.utils.migration_pause import admitted_maintenance_caller
from langflow.services.auth.keyring import mode, secret_keys
from langflow.services.deps import get_settings_service
from langflow.services.secrets import formats

MAINTENANCE_HEADER = "langflow_maintenance_caller"


def _signature(caller: str, task_id: str, task_name: str, secret: str | bytes) -> str:
    payload = json.dumps(["maintenance-v1", caller, task_id, task_name], separators=(",", ":"))
    key = secret.encode() if isinstance(secret, str) else secret
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()


def maintenance_task_headers(task_id: str, task_name: str) -> dict[str, dict[str, str]]:
    """Sign only the actual caller carried by an admitted server request."""
    caller = admitted_maintenance_caller()
    if caller is None:
        return {}
    value = str(caller)
    settings_service = get_settings_service()
    active_key = secret_keys(settings_service)[0]
    # The mode picks only what is signed; the derived key is the default, the key string itself is legacy.
    secret: str | bytes = (
        active_key
        if mode(settings_service) == "legacy"
        else formats.derive_key(active_key, formats.PURPOSE_MAINTENANCE_SIGNING)
    )
    return {MAINTENANCE_HEADER: {"caller": value, "signature": _signature(value, task_id, task_name, secret)}}


def verified_task_caller(headers: object, task_id: str, task_name: str) -> UUID | None:
    """Verify the envelope before rechecking current user privileges in the worker."""
    if not isinstance(headers, dict) or not isinstance(envelope := headers.get(MAINTENANCE_HEADER), dict):
        return None
    caller, signature = envelope.get("caller"), envelope.get("signature")
    if not isinstance(caller, str) or not isinstance(signature, str) or not signature.isascii():
        return None
    # Either signature is accepted for every key, so each mode verifies the other and a process on the
    # previous release still interoperates. Every candidate is compared; a match does not short-circuit.
    matches = [
        hmac.compare_digest(signature, _signature(caller, task_id, task_name, secret))
        for key in secret_keys(get_settings_service())
        for secret in (formats.derive_key(key, formats.PURPOSE_MAINTENANCE_SIGNING), key)
    ]
    if not any(matches):
        return None
    try:
        return UUID(caller)
    except ValueError:
        return None
