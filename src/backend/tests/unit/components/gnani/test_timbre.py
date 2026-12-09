import json
from base64 import b64decode

import httpx
import pytest

pytest.importorskip("lfx_bundles")

from langflow.schema.message import MessageResponse
from langflow.services.database.models.message.model import MessageTable
from lfx_bundles.gnani.timbre import GnaniTimbreComponent

from tests.base import ComponentTestBaseWithoutClient


class TestGnaniTimbre(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        return GnaniTimbreComponent

    @pytest.fixture
    def default_kwargs(self):
        return {
            "api_key": "test-gnani-key",
            "model": "timbre-v3.0",
            "voice": "Shivani",
            "input_text": "Hello",
            "container": "wav",
            "language": "en-IN",
            "speed": "1.0",
        }

    @pytest.fixture
    def file_names_mapping(self):
        return []

    @pytest.fixture(autouse=True)
    def inference(self, respx_mock):
        return respx_mock.post("https://api.vachana.ai/api/v1/tts/inference").mock(
            return_value=httpx.Response(200, content=b"generated audio")
        )

    @pytest.mark.parametrize(
        ("model", "voice", "speed", "container", "mime"),
        [
            ("timbre-v2.5", "Kaveri", "0.85", "wav", "audio/wav"),
            ("timbre-v3.0", "Shivani", "1.2", "mp3", "audio/mpeg"),
        ],
    )
    async def test_audio_message(self, default_kwargs, inference, model, voice, speed, container, mime):
        inputs = default_kwargs | {"model": model, "voice": voice, "speed": speed, "container": container}
        result = await GnaniTimbreComponent(**inputs).synthesize()
        # Chat Output supplies the sender and session before storing the message.
        result.sender, result.sender_name, result.session_id = "Machine", "AI", "test-session"
        stored = MessageTable.from_message(result)
        history = MessageResponse.model_validate(stored, from_attributes=True)
        (group,) = history.content_blocks
        (audio,) = group["contents"]
        assert audio["type"] == "audio"
        assert audio["mime_type"] == mime
        assert b64decode(audio["base64"]) == b"generated audio"
        request = inference.calls.last.request
        assert request.headers["X-API-Key-ID"] == "test-gnani-key"
        assert json.loads(request.content) == {
            "text": "Hello",
            "language": "en-IN",
            "model": model,
            "voice": voice,
            "speed": float(speed),
            "audio_config": {"container": container, "sample_rate": 24000},
        }

    def test_switch_model(self, default_kwargs):
        component = GnaniTimbreComponent(**default_kwargs)
        config = {key: {"value": val} for key, val in default_kwargs.items()}
        updated = component.update_build_config(config, "timbre-v2.5", "model")
        assert updated["voice"]["value"] == "Kaveri"
        assert "Shivani" not in updated["voice"]["options"]
        assert "hi-en" in updated["language"]["options"]
        assert updated["language"]["value"] == "en-IN"

    async def test_reject_wrong_voice(self, default_kwargs, inference):
        with pytest.raises(ValueError, match="voice and speed"):
            await GnaniTimbreComponent(**(default_kwargs | {"voice": "Kaveri"})).synthesize()
        assert not inference.called
