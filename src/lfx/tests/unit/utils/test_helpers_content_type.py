import pytest
from lfx.utils.helpers import build_content_type_from_extension


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("pdf", "application/pdf"),
        ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("summary.pdf", "application/pdf"),
        ("flow-doc.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("image.PNG", "image/png"),
        ("archive.tar.gz", "application/gzip"),
        ("notes.unknown", "application/octet-stream"),
        ("Makefile", "application/octet-stream"),
        ("", "application/octet-stream"),
    ],
)
def test_build_content_type_from_extension(value: str, expected: str):
    assert build_content_type_from_extension(value) == expected
