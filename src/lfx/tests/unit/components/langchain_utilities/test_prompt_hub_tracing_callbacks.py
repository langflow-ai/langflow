"""Formatting a Hub prompt retains workflow callbacks."""

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.prompts import PromptTemplate
from lfx.components.langchain_utilities.langchain_hub import LangChainHubPromptComponent


async def test_prompt_hub_keeps_workflow_callback(monkeypatch):
    class _RecordingCallback(BaseCallbackHandler):
        def __init__(self):
            self.prompt_runs = []

        def on_chain_start(self, _serialized, _inputs, *, run_id, **_kwargs):
            self.prompt_runs.append(run_id)

    callback = _RecordingCallback()
    monkeypatch.setattr(LangChainHubPromptComponent, "get_langchain_callbacks", lambda _self: [callback])
    monkeypatch.setattr(
        LangChainHubPromptComponent,
        "_fetch_langchain_hub_template",
        lambda _self: PromptTemplate.from_template("Hello"),
    )

    result = await LangChainHubPromptComponent().build_prompt()

    assert result.text == "Hello"
    assert len(callback.prompt_runs) == 1


def test_prompt_hub_uses_langchain_classic_hub(monkeypatch):
    template = PromptTemplate.from_template("Hello {name}")
    component = LangChainHubPromptComponent()
    component.langchain_api_key = "test-key"  # pragma: allowlist secret
    component.langchain_hub_prompt = "example/prompt"

    def fake_pull(prompt_name, *, api_key):
        assert prompt_name == "example/prompt"
        assert api_key == "test-key"  # pragma: allowlist secret
        return template

    monkeypatch.setattr("langchain_classic.hub.pull", fake_pull)

    assert component._fetch_langchain_hub_template() is template
