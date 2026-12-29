"""Credential destination checks shared by Bedrock components."""

from lfx.base.models.aws_constants import AWS_REGIONS
from lfx.base.models.provider_ssrf import ensure_credential_endpoint_allowed


def check_bedrock_destination(
    endpoint: str | None,
    region: str | None,
    access_key,
    secret_key,
    session_token,
    *,
    profile_name: str | None = None,
) -> None:
    """Check temporary credentials separately from the long-lived key pair."""
    if not endpoint:
        return
    default = None
    if region in AWS_REGIONS:
        from botocore.session import get_session

        resolver = get_session().get_component("endpoint_resolver")
        resolved = resolver.construct_endpoint("bedrock-runtime", region)
        if resolved:
            default = f"https://{resolved['hostname']}"
    for key in (access_key, secret_key, session_token):
        ensure_credential_endpoint_allowed(key, endpoint, default_url=default)
    # A boto3 session created with an explicit profile skips environment credentials.
    if not access_key and not secret_key and not profile_name:
        ensure_credential_endpoint_allowed(
            None,
            endpoint,
            default_url=default,
            sdk_env_fallback=("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"),
        )
