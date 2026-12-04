import pytest
from lfx.utils.helpers import build_content_type_from_extension


@pytest.mark.parametrize(
    ("extension", "expected_content_type"),
    [
        ("csv", "text/csv"),
        ("CSV", "text/csv"),
        ("JpEg", "image/jpeg"),
        ("unknown", "application/octet-stream"),
        ("", "application/octet-stream"),
    ],
)
def test_build_content_type_from_extension(extension, expected_content_type):
    assert build_content_type_from_extension(extension) == expected_content_type
