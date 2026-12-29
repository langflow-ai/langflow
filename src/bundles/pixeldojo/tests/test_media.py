import json
from unittest.mock import patch

import pytest
from lfx_pixeldojo.client import PixelDojoError
from lfx_pixeldojo.components.pixeldojo.media import PixelDojoMedia

IMAGE_URL = "https://example.org/ref.jpg"
VIDEO_URL = "https://example.org/clip.mp4"
CAPABILITIES = ("pixeldojo.media.generate", "pixeldojo.media.status")


@pytest.mark.parametrize(
    ("operation", "model", "inputs", "expected"),
    [
        ("Generate Image", "p-image", {}, {}),
        ("Edit Image", "p-image-edit", {"image_url": IMAGE_URL}, {"images": [IMAGE_URL]}),
        ("Generate Video", "p-video", {"seconds": 1}, {"duration": 1, "resolution": "720p"}),
        (
            "Animate Image",
            "p-video",
            {"image_url": IMAGE_URL, "seconds": 20},
            {"image": IMAGE_URL, "duration": 20, "resolution": "720p"},
        ),
    ],
)
def test_generation_payload(operation, model, inputs, expected):
    component = PixelDojoMedia(api_key="fixture", operation=operation, prompt="boat", **inputs)
    assert component.select_integration_capabilities(CAPABILITIES) == ("pixeldojo.media.generate",)
    assert component.outputs[0].method == "build_result"
    with patch("lfx_pixeldojo.client.PixelDojo._read", return_value={"jobId": "job_test", "status": "pending"}) as read:
        assert component.build_result().data == {"job_id": "job_test", "status": "pending", "url": None}
        read.assert_called_once()
    request = read.call_args.args[0]
    assert request.get_method() == "POST"
    assert request.full_url == f"https://pixeldojo.ai/api/v1/models/{model}/run"
    assert json.loads(request.data) == {"prompt": "boat", "aspect_ratio": "16:9", **expected}


@pytest.mark.parametrize(
    ("output", "url"),
    [
        ({"images": [IMAGE_URL, "https://example.org/other.jpg"]}, IMAGE_URL),
        ({"video": VIDEO_URL}, VIDEO_URL),
    ],
)
def test_check_job_reads_existing_result(output, url):
    component = PixelDojoMedia(api_key="fixture", operation="Check Job", job_id="job_test")
    assert component.select_integration_capabilities(CAPABILITIES) == ("pixeldojo.media.status",)
    job = {"jobId": "job_test", "status": "completed", "output": output}
    with patch("lfx_pixeldojo.client.PixelDojo._read", return_value=job) as read:
        assert component.build_result().data == {"job_id": "job_test", "status": "completed", "url": url}
        read.assert_called_once()
    request = read.call_args.args[0]
    assert request.get_method() == "GET"
    assert request.full_url == "https://pixeldojo.ai/api/v1/jobs/job_test"
    assert request.data is None
    assert not request.has_header("Idempotency-key")


def test_no_automatic_resubmission():
    component = PixelDojoMedia(api_key="fixture", operation="Generate Image", prompt="boat")
    with patch("lfx_pixeldojo.client.PixelDojo._read", side_effect=OSError) as read:
        with pytest.raises(PixelDojoError):
            component.build_result()
        read.assert_called_once()


@pytest.mark.parametrize(
    ("operation", "inputs", "message"),
    [
        ("Edit Image", {"image_url": "file:///tmp/test"}, "HTTPS"),
        ("Animate Image", {"image_url": "http://example.org/image.jpg"}, "HTTPS"),
        ("Generate Image", {"image_url": IMAGE_URL}, "Select Edit Image"),
        ("Generate Video", {"image_url": IMAGE_URL}, "Select Edit Image"),
        ("Generate Video", {"seconds": 0}, "1-20 seconds"),
        ("Generate Video", {"seconds": 21}, "1-20 seconds"),
        ("Generate Video", {"seconds": 1.5}, "1-20 seconds"),
        ("Generate Video", {"seconds": True}, "1-20 seconds"),
        ("Generate Image", {"prompt": " "}, "Supply a prompt"),
        ("Generate Image", {"job_id": "job_existing"}, "Select Check Job"),
        ("Check Job", {"job_id": "other"}, "PixelDojo job ID"),
    ],
)
def test_invalid_input_before_submission(operation, inputs, message):
    component = PixelDojoMedia(api_key="fixture", operation=operation, **{"prompt": "boat", **inputs})
    with patch("lfx_pixeldojo.client.PixelDojo._read") as read:
        with pytest.raises(ValueError, match=message):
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
