import pytest

pytest.importorskip("lfx_bundles")

from lfx_bundles.gnani.evon import GnaniEvonComponent

from tests.base import ComponentTestBaseWithoutClient


class TestGnaniEvon(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        return GnaniEvonComponent

    @pytest.fixture
    def default_kwargs(self):
        return {"api_key": "test-gnani-key", "stream": False}

    @pytest.fixture
    def file_names_mapping(self):
        return []

    @pytest.fixture
    def skipped_outputs(self):
        return {"text_output": "Requires a live Gnani account."}

    def test_agent_model(self, default_kwargs):
        component = GnaniEvonComponent(**default_kwargs)
        model = component.build_model()
        assert model.model_name == "evon-v3.5"
        assert model.openai_api_base == "https://api.vachana.ai/v1"
        assert component.supports_tool_calling(model)

    def test_missing_key(self):
        with pytest.raises(ValueError, match="Gnani API key"):
            GnaniEvonComponent(api_key="").build_model()

    def test_chat_completion(self, default_kwargs, respx_mock):
        import json

        import httpx

        route = respx_mock.post("https://api.vachana.ai/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={"choices": [{"index": 0, "message": {"role": "assistant", "content": "Hello"}}]},
            )
        )
        model = GnaniEvonComponent(**default_kwargs).build_model()
        assert model.invoke("Say hello").content == "Hello"
        request = route.calls.last.request
        assert request.headers["Authorization"] == "Bearer test-gnani-key"
        assert json.loads(request.content)["model"] == "evon-v3.5"
