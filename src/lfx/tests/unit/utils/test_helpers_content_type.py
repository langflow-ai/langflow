import pytest
from lfx.utils import helpers
from lfx.utils.helpers import build_content_type_from_extension


@pytest.mark.parametrize(
    ("extension", "expected"),
    [
        ("htm", "text/html"),
        ("md", "text/markdown"),
        ("pdf", "application/pdf"),
    ],
)
def test_build_content_type_from_extension(extension: str, expected: str) -> None:
    assert build_content_type_from_extension(extension) == expected


def test_build_content_type_from_extension_uses_mimetypes_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helpers.mimetypes, "guess_type", lambda _: ("application/x-test", None))

    assert build_content_type_from_extension("custom") == "application/x-test"


def test_build_content_type_from_extension_uses_octet_stream_for_unknown_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(helpers.mimetypes, "guess_type", lambda _: (None, None))

    assert build_content_type_from_extension("unknown") == "application/octet-stream"
