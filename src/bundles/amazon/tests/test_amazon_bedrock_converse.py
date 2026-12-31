"""Regression tests for Bedrock Converse model configuration and request fields."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from botocore.stub import Stubber
from lfx.graph.vertex.param_handler import ParameterHandler
from lfx_amazon.components.amazon.amazon_bedrock_converse import AmazonBedrockConverseComponent

_FAKE_AWS_ACCESS_KEY_ID = "AKIAFAKEFAKEFAKEFAKE"  # pragma: allowlist secret
_FAKE_AWS_SECRET_ACCESS_KEY = "fake-secret"  # noqa: S105  # pragma: allowlist secret


def _component(**overrides) -> AmazonBedrockConverseComponent:
    component = AmazonBedrockConverseComponent()
    component.model_id = "anthropic.claude-3-5-sonnet-20241022-v2:0"
    component.aws_access_key_id = _FAKE_AWS_ACCESS_KEY_ID
    component.aws_secret_access_key = _FAKE_AWS_SECRET_ACCESS_KEY
    component.region_name = "us-east-1"
    component.temperature = 0.7
    component.max_tokens = 4096
    component.top_p = 0.9
    component.top_k = 250
    component.disable_streaming = False
    component.additional_model_fields = []
    for name, value in overrides.items():
        setattr(component, name, value)
    return component


def test_top_k_reaches_additional_model_request_fields():
    model = _component(top_k=17).build_model()

    assert model.additional_model_request_fields == {"top_k": 17}


def test_user_supplied_additional_model_fields_can_override_top_k():
    model = _component(top_k=17, additional_model_fields=[{"top_k": 99}]).build_model()

    assert model.additional_model_request_fields == {"top_k": 99}


def test_top_k_omitted_when_unset():
    model = _component(top_k=None).build_model()

    assert not model.additional_model_request_fields


# Meta, Amazon Titan and AI21 document no top_k at all and Cohere spells it "k", so
# Bedrock rejects the whole Converse call when top_k is sent to them. The input carries
# a default of 250 that every saved flow persists, so an ungated send would break flows
# on those providers that work today.
@pytest.mark.parametrize(
    "model_id",
    [
        "meta.llama3-1-70b-instruct-v1:0",
        "amazon.titan-text-premier-v1:0",
        "cohere.command-r-plus-v1:0",
        "ai21.jamba-1-5-large-v1:0",
        # Mistral Large speaks the chat-completion schema, which has no top_k, and the
        # text-completion models cap it below this component's default of 250.
        "mistral.mistral-large-2407-v1:0",
        "mistral.mistral-7b-instruct-v0:2",
    ],
)
def test_top_k_not_sent_to_providers_without_it(model_id):
    model = _component(model_id=model_id, top_k=250).build_model()

    assert not model.additional_model_request_fields


# Every geography prefix langchain-aws strips before resolving the provider
# (MODEL_ID_GEO_PREFIXES in langchain_aws/utils.py). ChatBedrockConverse resolves
# provider="anthropic" for all of them, so the component must not disagree.
_GEO_PREFIXES = ("us", "eu", "apac", "global", "us-gov", "sa", "amer", "jp", "au")


@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic.claude-3-5-sonnet-20241022-v2:0",
        *(f"{prefix}.anthropic.claude-3-5-sonnet-20240620-v1:0" for prefix in _GEO_PREFIXES),
    ],
)
def test_top_k_sent_to_providers_that_support_it(model_id):
    model = _component(model_id=model_id, top_k=42).build_model()

    assert model.additional_model_request_fields == {"top_k": 42}


@pytest.mark.parametrize("prefix", _GEO_PREFIXES)
def test_top_k_still_gated_behind_the_provider_for_prefixed_ids(prefix):
    """Stripping the geography must not turn the gate into a pass-through."""
    model = _component(model_id=f"{prefix}.meta.llama3-1-70b-instruct-v1:0", top_k=250).build_model()

    assert not model.additional_model_request_fields


def test_additional_model_fields_still_reach_unsupported_providers():
    """A user who knows their provider's own key can still pass it explicitly."""
    model = _component(
        model_id="meta.llama3-1-70b-instruct-v1:0",
        top_k=250,
        additional_model_fields=[{"max_gen_len": 512}],
    ).build_model()

    assert model.additional_model_request_fields == {"max_gen_len": 512}


@pytest.mark.parametrize(
    "additional_model_fields",
    [
        {"qa_marker": "keep-me", "top_k": 99},
        [{"qa_marker": "keep-me"}, {"top_k": 99}],
    ],
)
def test_additional_model_fields_reach_converse_request(additional_model_fields):
    model = _component(additional_model_fields=additional_model_fields).build_model()
    response = {
        "output": {"message": {"role": "assistant", "content": [{"text": "pong"}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
        "metrics": {"latencyMs": 1},
    }
    expected_params = {
        "modelId": model.model_id,
        "messages": [{"role": "user", "content": [{"text": "ping"}]}],
        "system": [],
        "inferenceConfig": {"maxTokens": 4096, "temperature": 0.7, "topP": 0.9},
        "additionalModelRequestFields": {"qa_marker": "keep-me", "top_k": 99},
    }

    with Stubber(model.client) as stubber:
        stubber.add_response("converse", response, expected_params)
        assert model.invoke("ping").text == "pong"
        stubber.assert_no_pending_responses()


def test_additional_model_fields_survive_parameter_normalization():
    vertex = SimpleNamespace(
        data={
            "node": {
                "template": {
                    "additional_model_fields": {
                        "type": "dict",
                        "value": [{"qa_marker": "keep-me"}],
                        "show": True,
                    }
                }
            }
        },
        display_name="Amazon Bedrock Converse",
    )
    params, _ = ParameterHandler(vertex, storage_service=None).process_field_parameters()
    model = _component(**params).build_model()

    assert model.additional_model_request_fields == {"top_k": 250, "qa_marker": "keep-me"}


def test_model_id_template_accepts_custom_inference_profiles():
    model_id = "us.anthropic.claude-opus-5-5"
    component = AmazonBedrockConverseComponent().set(
        model_id=model_id,
        aws_access_key_id=_FAKE_AWS_ACCESS_KEY_ID,
        aws_secret_access_key=_FAKE_AWS_SECRET_ACCESS_KEY,
    )
    template = component.to_frontend_node()["data"]["node"]["template"]["model_id"]

    assert model_id not in template["options"]
    assert template["combobox"] is True
    assert template["value"] == model_id
    assert component.build_model().model_id == model_id


@pytest.mark.parametrize("field", ["aws_access_key_id", "aws_secret_access_key", "aws_session_token"])
@pytest.mark.parametrize("kind", ["chat", "embeddings", "converse"])
def test_bedrock_checks_each_credential_before_client_creation(monkeypatch, field, kind):
    from lfx_amazon.components.amazon.amazon_bedrock_embedding import AmazonBedrockEmbeddingsComponent
    from lfx_amazon.components.amazon.amazon_bedrock_model import AmazonBedrockComponent

    value = "fixture-operator-value"
    monkeypatch.setenv(field.upper(), value)
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    component = {
        "chat": AmazonBedrockComponent,
        "embeddings": AmazonBedrockEmbeddingsComponent,
        "converse": AmazonBedrockConverseComponent,
    }[kind]()
    setattr(component, field, value)
    component.endpoint_url = "https://models.example"

    build = component.build_embeddings if kind == "embeddings" else component.build_model
    with pytest.raises(ValueError, match="server-provisioned"):
        build()


@pytest.mark.parametrize("region", ["cn-north-1", "cn-northwest-1"])
def test_bedrock_uses_partition_hostname_for_credentials(monkeypatch, region):
    from lfx_amazon.credentials import check_bedrock_destination

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _FAKE_AWS_ACCESS_KEY_ID)
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    endpoint = f"https://bedrock-runtime.{region}.amazonaws.com.cn"
    check_bedrock_destination(endpoint, region, None, None, None)
    with pytest.raises(ValueError, match="server-provisioned"):
        check_bedrock_destination(endpoint.removesuffix(".cn"), region, None, None, None)


@pytest.mark.parametrize("kind", ["chat", "embeddings", "converse"])
def test_bedrock_profile_does_not_use_unrelated_environment_credentials(monkeypatch, kind):
    from lfx_amazon.components.amazon.amazon_bedrock_embedding import AmazonBedrockEmbeddingsComponent
    from lfx_amazon.components.amazon.amazon_bedrock_model import AmazonBedrockComponent

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _FAKE_AWS_ACCESS_KEY_ID)
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    monkeypatch.delenv("AWS_BEARER_TOKEN_BEDROCK", raising=False)
    component = {
        "chat": AmazonBedrockComponent,
        "embeddings": AmazonBedrockEmbeddingsComponent,
        "converse": AmazonBedrockConverseComponent,
    }[kind]()
    component.endpoint_url = "https://models.example"
    component.aws_access_key_id = ""
    component.aws_secret_access_key = ""
    component.aws_session_token = ""
    component.credentials_profile_name = "selected"
    build = component.build_embeddings if kind == "embeddings" else component.build_model
    model = "ChatBedrock" if kind == "chat" else "BedrockEmbeddings"
    # Converse chooses its boto3 session inside LangChain. Exercise that choice.
    model_patch = nullcontext() if kind == "converse" else patch(f"langchain_aws.{model}")
    with patch("boto3.Session") as session, model_patch:
        build()
        assert session.called
        assert all(call.kwargs == {"profile_name": "selected"} for call in session.call_args_list)
    component.credentials_profile_name = ""
    with pytest.raises(ValueError, match="server-provisioned"):
        build()


def test_bedrock_uses_sdk_region_only_when_region_is_unset(monkeypatch):
    from lfx_amazon.credentials import check_bedrock_destination

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _FAKE_AWS_ACCESS_KEY_ID)
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    endpoint = "https://bedrock-runtime.us-east-1.amazonaws.com"
    check_bedrock_destination(endpoint, None, None, None, None)
    with pytest.raises(ValueError, match="server-provisioned"):
        check_bedrock_destination(endpoint, "us-west-2", None, None, None)
    with pytest.raises(ValueError, match="server-provisioned"):
        check_bedrock_destination("https://models.example", None, None, None, None)


def test_converse_region_precedes_default_region(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _FAKE_AWS_ACCESS_KEY_ID)
    component = _component(region_name=None, endpoint_url="https://bedrock-runtime.us-west-2.amazonaws.com")
    with patch("boto3.Session") as session:
        component.build_model()
        assert session.return_value.client.call_args_list[0].kwargs["region_name"] == "us-west-2"
    component.endpoint_url = "https://bedrock-runtime.us-east-1.amazonaws.com"
    with pytest.raises(ValueError, match="server-provisioned"):
        component.build_model()


def test_converse_profile_does_not_override_environment_bearer_token(monkeypatch, tmp_path):
    config = tmp_path / "config"
    config.write_text("[default]\nregion = us-east-1\n[profile selected]\nregion = us-west-2\n", encoding="utf-8")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "fixture-operator-value")
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    component = _component(
        aws_access_key_id="",
        aws_secret_access_key="",
        aws_session_token="",
        credentials_profile_name="selected",
        region_name=None,
        endpoint_url="https://bedrock-runtime.us-west-2.amazonaws.com",
    )
    # The bearer-token client has no selected profile, so only the default region is canonical.
    with patch("boto3.Session"), pytest.raises(ValueError, match="server-provisioned"):
        component.build_model()
