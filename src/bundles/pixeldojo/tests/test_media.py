from unittest.mock import patch

import pytest
from lfx_pixeldojo.client import PixelDojoError
from lfx_pixeldojo.components.pixeldojo.media import PixelDojoMedia


def test_modes():
    with patch(
        "lfx_pixeldojo.client.PixelDojo._read",
        return_value={"jobId": "job_test", "status": "pending"},
    ) as read:
        for mode, model in [
            ("Generate Image", "p-image"),
            ("Edit Image", "p-image-edit"),
            ("Generate Video", "p-video"),
            ("Animate Image", "p-video"),
            ("Check Job", None),
        ]:
            component = PixelDojoMedia(
                api_key="fixture",
                operation=mode,
                prompt="boat",
                seconds=3,
                image_url="https://example.org/ref.jpg" if mode in ("Edit Image", "Animate Image") else "",
                job_id="" if model else "job_test",
            )
            capabilities = ("pixeldojo.media.generate", "pixeldojo.media.status")
            expected = "pixeldojo.media.generate" if model else "pixeldojo.media.status"
            assert component.select_integration_capabilities(capabilities) == (expected,)
            assert component.outputs[0].method == "build_result"
            assert component.build_result().data["job_id"] == "job_test"
            req = read.call_args.args[0]
            assert req.full_url.endswith("/models/" + model + "/run" if model else "/jobs/job_test")
        assert read.call_count == 5


def test_no_automatic_resubmission():
    component = PixelDojoMedia(api_key="fixture", operation="Generate Image", prompt="boat")
    with patch("lfx_pixeldojo.client.PixelDojo._read", side_effect=OSError) as read:
        with pytest.raises(PixelDojoError):
            component.build_result()
        read.assert_called_once()


def test_invalid_reference_before_submission():
    component = PixelDojoMedia(api_key="fixture", operation="Edit Image", prompt="boat", image_url="file:///tmp/test")
    with patch("lfx_pixeldojo.client.PixelDojo._read") as read:
        with pytest.raises(ValueError, match="HTTPS"):
            component.build_result()
        read.assert_not_called()


def test_build_sets_inputs_without_submitting():
    component = PixelDojoMedia(api_key="fixture", operation="Generate Image")
    with patch("lfx_pixeldojo.client.PixelDojo._read") as read:
        component.build(operation="Check Job", job_id="job_test")
        read.assert_not_called()
    assert component.operation == "Check Job"
    assert component.job_id == "job_test"
    assert component.select_integration_capabilities(("pixeldojo.media.generate",)) == ()
