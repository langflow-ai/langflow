"""Credential destination checks shared by Bedrock components."""

from lfx.base.models.aws_constants import AWS_REGIONS
from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed


def check_bedrock_destination(endpoint: str | None, region: str | None, access_key, secret_key, session_token) -> None:
    """Check temporary credentials separately from the long-lived key pair."""
    if not endpoint:
        return
    default = f"https://bedrock-runtime.{region}.amazonaws.com" if region in AWS_REGIONS else None
    for key in (access_key, secret_key, session_token):
        ensure_credential_endpoint_allowed(key, endpoint, default_url=default)
    if not access_key and not secret_key:
        ensure_credential_endpoint_allowed(
            None,
            endpoint,
            default_url=default,
            sdk_env_fallback=("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"),
        )
