import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from lfx.integrations.capabilities import IntegrationCapabilityManifest
from lfx_pixelrouter import PixelRouterGenerationComponent
from lfx_pixelrouter import client as router

KEY = "pr_test_" + "0" * 48
ID = "gen_00000000-0000-0000-0000-000000000001"
BALANCE = {"frozen": False, "available_usd": 4}
QUOTE = {"model": "example/model", "type": "image", "cost_usd": 0.1}
PENDING = dict(QUOTE, id=ID, status="pending")
DONE = dict(PENDING, status="completed", output="/media/example.png")


class ClientTests(unittest.TestCase):
    def run_job(self, *responses):
        with patch.object(router, "request", side_effect=responses) as self.api:
            return router.generate("image", "lake", "16:9", key=KEY, limit=0.2, pause=lambda _: None)

    def test_poll_by_id(self):
        job = self.run_job(QUOTE, QUOTE, BALANCE, PENDING, DONE)
        assert job["url"] == "https://pixelrouter.ai/media/example.png"
        assert job["cost_usd"] == 0
        submit = self.api.call_args_list[3].args
        assert submit[2]["model"] == QUOTE["model"]
        assert submit[2]["max_cost"] == 0.1
        assert submit[3]
        self.api.assert_called_with(KEY, "generations/" + ID, timeout=45)

    def test_no_poll_after_deadline(self):
        pause = Mock()
        with (
            patch.object(router, "time") as clock,
            patch.object(router, "request", side_effect=[QUOTE, QUOTE, BALANCE, PENDING]) as api,
        ):
            clock.monotonic.side_effect = [0, 899, 899, 900]
            with pytest.raises(RuntimeError, match=ID):
                router.generate("image", "lake", "16:9", key=KEY, limit=0.2, pause=pause)
        pause.assert_called_once_with(1)
        assert api.call_count == 4

    def test_late_completion_rejected(self):
        with patch.object(router, "time") as clock:
            clock.monotonic.side_effect = [0, 892, 892, 897, 901]
            with pytest.raises(RuntimeError, match=ID):
                self.run_job(QUOTE, QUOTE, BALANCE, {"id": ID, "status": "pending"}, DONE)
        self.api.assert_called_with(KEY, "generations/" + ID, timeout=3)

    def test_block_before_submit(self):
        for responses in [
            [dict(QUOTE, cost_usd=1)],
            [QUOTE, dict(QUOTE, cost_usd=0.15)],
            [QUOTE, QUOTE, dict(BALANCE, key_remaining_usd=0)],
        ]:
            with pytest.raises(ValueError, match="Pixel Router"):
                self.run_job(*responses)
            assert not any(c.args[1] == "generations" for c in self.api.call_args_list)

    def test_no_second_submission(self):
        for final in [
            RuntimeError("timeout"),
            dict(DONE, status="failed"),
            dict(DONE, output="https://example.org/image.png"),
            dict(DONE, id=ID + "0"),
        ]:
            with pytest.raises((RuntimeError, ValueError)):
                self.run_job(QUOTE, QUOTE, BALANCE, PENDING, final)
            assert sum(c.args[1] == "generations" for c in self.api.call_args_list) == 1


class ComponentTests(unittest.TestCase):
    def test_component(self):
        component = PixelRouterGenerationComponent(
            api_key=KEY, prompt="lake", media_type="video", model_id="auto", ratio="16:9", max_usd=2.0, allow_live=False
        )
        with patch.object(
            router,
            "request",
            side_effect=[dict(QUOTE, type="video")] * 2
            + [BALANCE, dict(DONE, type="video", output="/media/sample.mp4")],
        ):
            result = asyncio.run(component.generate_media())
        assert result.data["url"] == "https://pixelrouter.ai/media/sample.mp4"

    def test_live_requires_confirmation(self):
        component = PixelRouterGenerationComponent(api_key="pr_live_" + "0" * 64, allow_live=False)
        with pytest.raises(ValueError, match="enable live"):
            asyncio.run(component.generate_media())


def test_integration_action():
    root = Path(__file__).resolve().parents[1] / "src/lfx_pixelrouter"
    extension = json.loads((root / "extension.json").read_text(encoding="utf-8"))
    (ref,) = extension["integrations"]
    path = root / "components" / ref["bundle"] / ref["path"]
    manifest = IntegrationCapabilityManifest.model_validate_json(path.read_bytes())
    assert manifest.provider_id == ref["provider_id"] == "pixelrouter"
    (profile,) = manifest.auth_profiles
    (action,) = manifest.capabilities
    assert profile.kind == "api_key"
    assert action.component_ref == PixelRouterGenerationComponent.__name__
    assert action.risk == "write"
    assert "integrations.pixelrouter.media.generate" in action.policy_keys
