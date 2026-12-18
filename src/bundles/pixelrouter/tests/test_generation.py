import asyncio
import unittest
from unittest.mock import patch

from lfx_pixelrouter import PixelRouterGenerationComponent
from lfx_pixelrouter import client as router

KEY = "pr_test_" + "0" * 48
ID = "gen_00000000-0000-0000-0000-000000000001"
BALANCE = dict(frozen=False, available_usd=4)
QUOTE = dict(model="example/model", type="image", cost_usd=0.1)
PENDING = dict(QUOTE, id=ID, status="pending")
DONE = dict(PENDING, status="completed", output="/media/example.png")


class ClientTests(unittest.TestCase):
    def run_job(self, *responses):
        with patch.object(router, "request", side_effect=responses) as self.api:
            return router.generate("image", "lake", "16:9", key=KEY, limit=0.2, pause=lambda _: None)

    def test_poll_by_id(self):
        job = self.run_job(QUOTE, QUOTE, BALANCE, PENDING, DONE)
        self.assertEqual(job["url"], "https://pixelrouter.ai/media/example.png")
        self.assertEqual(job["cost_usd"], 0)
        submit = self.api.call_args_list[3].args
        self.assertEqual(submit[2]["model"], QUOTE["model"])
        self.assertEqual(submit[2]["max_cost"], 0.1)
        self.assertTrue(submit[3])
        self.api.assert_called_with(KEY, "generations/" + ID)

    def test_block_before_submit(self):
        for responses in [
            [dict(QUOTE, cost_usd=1)],
            [QUOTE, dict(QUOTE, cost_usd=0.15)],
            [QUOTE, QUOTE, dict(BALANCE, key_remaining_usd=0)],
        ]:
            with self.assertRaises(ValueError):
                self.run_job(*responses)
            self.assertFalse(any(c.args[1] == "generations" for c in self.api.call_args_list))

    def test_no_second_submission(self):
        for final in [
            RuntimeError("timeout"),
            dict(DONE, status="failed"),
            dict(DONE, output="https://example.org/image.png"),
            dict(DONE, id=ID + "0"),
        ]:
            with self.assertRaises((RuntimeError, ValueError)):
                self.run_job(QUOTE, QUOTE, BALANCE, PENDING, final)
            self.assertEqual(sum(c.args[1] == "generations" for c in self.api.call_args_list), 1)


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
        self.assertEqual(result.data["url"], "https://pixelrouter.ai/media/sample.mp4")

    def test_live_requires_confirmation(self):
        component = PixelRouterGenerationComponent(api_key="pr_live_" + "0" * 64, allow_live=False)
        with self.assertRaisesRegex(ValueError, "enable live"):
            asyncio.run(component.generate_media())
