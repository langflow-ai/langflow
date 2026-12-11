import httpx
import pytest

pytest.importorskip("lfx_bundles")

from lfx_bundles.gnani.prisma import GnaniPrismaComponent

from tests.base import ComponentTestBaseWithoutClient


class TestGnaniPrisma(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        return GnaniPrismaComponent

    @pytest.fixture
    def default_kwargs(self, tmp_path):
        path = tmp_path / "clip.wav"
        path.write_bytes(b"sample recording")
        return {
            "api_key": "test-gnani-key",
            "audio_file": str(path),
            "model": "prisma-v3.0",
            "language_codes": ["indic-auto"],
        }

    @pytest.fixture
    def file_names_mapping(self):
        return []

    @pytest.fixture(autouse=True)
    def transcription(self, respx_mock, monkeypatch):
        from lfx.services.deps import get_settings_service

        monkeypatch.setattr(get_settings_service().settings, "restrict_local_file_access", False)
        return respx_mock.post("https://api.vachana.ai/stt/v3").mock(
            return_value=httpx.Response(200, json={"transcript": "Hello"})
        )

    @pytest.mark.parametrize(("model", "codes"), [("prisma-v3.0", ["hi-IN", "en-IN"]), ("prisma-v2.5", ["en-IN"])])
    async def test_transcribe(self, model, codes, default_kwargs, transcription):
        component = GnaniPrismaComponent(**(default_kwargs | {"model": model, "language_codes": codes}))
        assert (await component.transcribe()).text == "Hello"
        request = transcription.calls.last.request
        assert request.headers["X-API-Key-ID"] == "test-gnani-key"
        assert ",".join(codes).encode() in request.content
        assert b"sample recording" in request.content
        assert (b'name="model"' in request.content) == (model == "prisma-v3.0")

    async def test_auto_detection_is_v3_only(self, default_kwargs, transcription):
        with pytest.raises(ValueError, match="one language"):
            await GnaniPrismaComponent(**(default_kwargs | {"model": "prisma-v2.5"})).transcribe()
        assert not transcription.called

    async def test_provider_error(self, default_kwargs, transcription):
        transcription.mock(return_value=httpx.Response(401))
        with pytest.raises(httpx.HTTPStatusError) as error:
            await GnaniPrismaComponent(**default_kwargs).transcribe()
        assert error.value.response.status_code == 401
