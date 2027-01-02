"""Check that interrupted file processing releases its child process and streams."""

import asyncio
import subprocess
import sys
from unittest.mock import patch

import pytest
from lfx.components.files_ingestion.file_description_generator import FileDescriptionGeneratorComponent
from lfx.schema import Data
from lfx_docling.components.docling.docling_inline import DoclingInlineComponent


@pytest.fixture
def worker():
    with subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as proc:
        try:
            yield proc
        finally:
            proc.kill()


def test_description_worker_is_reaped_if_writing_config_is_interrupted(worker):
    component = FileDescriptionGeneratorComponent()
    component.file_data = [Data(data={"file_path": "notes.txt"})]
    with (
        patch("lfx.utils.file_path_security.is_local_file_access_restricted", return_value=False),
        patch.object(component, "_serialize_llm", return_value={}),
        patch("subprocess.Popen", return_value=worker),
        patch.object(worker.stdin, "write", side_effect=asyncio.CancelledError),
        pytest.raises(asyncio.CancelledError),
    ):
        component.generate_descriptions()

    assert worker.returncode is not None
    assert worker.stdin.closed
    assert worker.stdout.closed
    assert worker.stderr.closed


def test_docling_worker_is_reaped_if_reporting_progress_is_interrupted(worker, tmp_path):
    component = DoclingInlineComponent()
    component.pic_desc_llm = None
    file = component.BaseFile(Data(), tmp_path / "notes.txt")
    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch("subprocess.Popen", return_value=worker),
        patch.object(component, "log", side_effect=asyncio.CancelledError),
        pytest.raises(asyncio.CancelledError),
    ):
        component.process_files([file])

    assert worker.returncode is not None
    assert worker.stdin.closed
