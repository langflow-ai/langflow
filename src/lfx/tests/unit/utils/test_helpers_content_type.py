import pytest
from lfx.utils.helpers import build_content_type_from_extension


@pytest.mark.parametrize(
    ("extension", "expected"),
    [
        ("htm", "text/html"),
        ("md", "text/markdown"),
        ("pdf", "application/pdf"),
        ("unknown", "application/octet-stream"),
    ],
)
def test_build_content_type_from_extension(extension: str, expected: str) -> None:
    assert build_content_type_from_extension(extension) == expected


def test_build_content_type_from_extension_uses_mimetypes_fallback() -> None:
    assert build_content_type_from_extension("webp") == "image/webp"
