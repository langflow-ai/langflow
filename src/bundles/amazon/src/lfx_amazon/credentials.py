"""Credential destination checks shared by Bedrock components."""

import os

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
    converse: bool = False,
) -> None:
    """Check temporary credentials separately from the long-lived key pair."""
    if not endpoint:
        return
    from botocore.session import get_session

    session = get_session()
    # LangChain checks AWS_REGION first. Its bearer-token client skips the selected profile.
    bearer_token = None
    if converse:
        region = region or os.getenv("AWS_REGION")
        bearer_token = os.getenv("AWS_BEARER_TOKEN_BEDROCK")
    if not region:
        use_profile = not bearer_token if converse else not (access_key or secret_key)
        if profile_name and use_profile:
            session.set_config_variable("profile", profile_name)
        region = session.get_config_variable("region")

    default = None
    if region in AWS_REGIONS:
        resolver = session.get_component("endpoint_resolver")
        resolved = resolver.construct_endpoint("bedrock-runtime", region)
        if resolved:
            default = f"https://{resolved['hostname']}"
    for key in (access_key, secret_key, session_token, bearer_token):
        ensure_credential_endpoint_allowed(key, endpoint, default_url=default)
    # A boto3 session created with an explicit profile skips environment credentials.
    if not access_key and not secret_key and not profile_name:
        ensure_credential_endpoint_allowed(
            None,
            endpoint,
            default_url=default,
            sdk_env_fallback=("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"),
        )
