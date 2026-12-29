"""The voice tool set and its reviews, without a server."""

import json

from langflow.voice_control.session import VoiceModel, pick_voice_model, session_config
from langflow.voice_control.tools import ACTS_ON_FLOW, FLOW_TOOLS, SCREEN_TOOLS, needs_review, voice_tools
from lfx.base.models.unified_models.credentials import model_status_key
from lfx.mcp.tool_meta import TOOL_META
from lfx.services.model_provider_policy import (
    ModelProviderPolicyContext,
    ModelProviderPolicyPurpose,
    ModelProviderPolicySnapshot,
)

VOICE_KEY = model_status_key("OpenAI", "gpt-live-1.2", "voice")


def _policy(*, blocked=(), allowed=("openai",)):
    return ModelProviderPolicySnapshot(
        context=ModelProviderPolicyContext(user_id="user"),
        purpose=ModelProviderPolicyPurpose.USE,
        candidate_provider_ids=frozenset({"openai"}),
        allowed_provider_ids=frozenset(allowed),
        blocked_model_keys=frozenset(blocked),
    )


def test_a_destructive_tool_needs_review_unless_the_canvas_can_undo_it():
    reviewed = {name for name in FLOW_TOOLS if needs_review(name, on_canvas=True)}
    destructive = {name for name in FLOW_TOOLS if TOOL_META[name].destructive}
    assert "delete_flow" in reviewed
    assert destructive - reviewed == {"remove_component", "disconnect_components"}
    assert {name for name in FLOW_TOOLS if needs_review(name, on_canvas=False)} == destructive


async def test_every_flow_tool_exists_and_no_name_repeats():
    names = [tool["name"] for tool in await voice_tools(frozenset())]
    assert set(names) == FLOW_TOOLS | {tool["name"] for tool in SCREEN_TOOLS}
    assert len(names) == len(set(names))


async def test_the_open_flow_is_offered_to_exactly_the_tools_that_take_a_flow():
    takes_flow = {
        tool["name"] for tool in await voice_tools(frozenset()) if "flow_id" in tool["parameters"]["properties"]
    }
    assert takes_flow - {"go_to_page"} == ACTS_ON_FLOW


async def test_the_operators_mcp_limits_also_limit_the_voice_tools():
    names = {tool["name"] for tool in await voice_tools(frozenset({"delete_flow"}))}
    assert "delete_flow" not in names


def test_the_voice_model_must_be_on_and_allowed():
    assert pick_voice_model(set(), set(), _policy()) is None
    assert pick_voice_model({VOICE_KEY}, set(), _policy()) == VoiceModel("OpenAI", "gpt-live-1.2")
    assert pick_voice_model({VOICE_KEY}, {VOICE_KEY}, _policy()) is None
    assert pick_voice_model({VOICE_KEY}, set(), _policy(allowed=())) is None
    assert pick_voice_model({VOICE_KEY}, set(), _policy(blocked={"openai::voice::gpt-live-1.2"})) is None


async def test_the_session_config_fits_the_provider_limits():
    config = session_config(
        VoiceModel("OpenAI", "gpt-live-1.2"), await voice_tools(frozenset()), {"path": "/flows"}, []
    )
    # About 4 characters per token, and the provider refuses instructions over 16,384 tokens.
    assert len(config["instructions"]) < 16_384 * 4
    assert 5 <= config["idle_timeout_s"] <= 60
    json.dumps(config)
