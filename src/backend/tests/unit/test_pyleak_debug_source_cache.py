"""Keep cold debug-source reads outside the monitored application event loop."""

import asyncio
import importlib.util
import linecache
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest
from pyleak.base import PyleakExceptionGroup
from pyleak.combined import CombinedLeakDetector, PyLeakConfig
from pyleak.eventloop import EventLoopBlockError

from tests.debug_source_cache import warm_debug_source_cache


def test_warming_sources_does_not_evaluate_lazy_module_attributes(monkeypatch: pytest.MonkeyPatch):
    module = ModuleType("lazy_source_fixture")

    def unexpected_lookup(name):
        msg = f"Source warmup evaluated lazy module attribute {name}"
        raise AssertionError(msg)

    module.__getattr__ = unexpected_lookup
    monkeypatch.setitem(sys.modules, module.__name__, module)
    warm_debug_source_cache()


@pytest.fixture
def cold_debug_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = tmp_path / "cold_debug_source.py"
    source.write_text("import asyncio\nasync def schedule():\n    await asyncio.to_thread(lambda: None)\n")
    spec = importlib.util.spec_from_file_location("cold_debug_source", source)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, "cold_debug_source", module)
    linecache.cache.pop(str(source), None)

    original_updatecache = linecache.updatecache
    read_delayed = False

    def slow_cold_read(filename, *args, **kwargs):
        nonlocal read_delayed
        if filename == str(source) and not read_delayed:
            read_delayed = True
            # Model a cold/loaded runner's source read, without slowing graph code.
            time.sleep(0.35)
        return original_updatecache(filename, *args, **kwargs)

    monkeypatch.setattr(linecache, "updatecache", slow_cold_read)
    yield module
    linecache.cache.pop(str(source), None)


def leak_detector() -> CombinedLeakDetector:
    config = PyLeakConfig(enable_task_creation_tracking=True, thread_name_filter=r"^(?!asyncio_\d+$).*")
    return CombinedLeakDetector(config, is_async=True)


@pytest.mark.parametrize("warm_sources", [False, True])
async def test_debug_future_source_reads_are_warmed_before_monitoring(cold_debug_source, warm_sources):
    async def run_probe():
        async with leak_detector():
            assert asyncio.get_running_loop().get_debug()
            await asyncio.sleep(0.05)
            await cold_debug_source.schedule()
            await asyncio.sleep(0.05)

    if warm_sources:
        warm_debug_source_cache()
        await run_probe()
    else:
        with pytest.raises(PyleakExceptionGroup) as exc_info:
            await run_probe()
        assert any(isinstance(exc, EventLoopBlockError) for exc in exc_info.value.exceptions)


async def test_warmed_sources_still_detect_application_blocking():
    warm_debug_source_cache()

    async def block_application_loop():
        async with leak_detector() as detector:
            assert detector.config.blocking_threshold == 0.2
            assert detector.config.tasks
            assert detector.config.threads
            assert detector.config.blocking
            assert detector.config.enable_task_creation_tracking
            await asyncio.sleep(0.05)
            time.sleep(0.4)  # noqa: ASYNC251 - deliberate application stall must remain detectable

    with pytest.raises(PyleakExceptionGroup) as exc_info:
        await block_application_loop()
    assert any(isinstance(exc, EventLoopBlockError) for exc in exc_info.value.exceptions)
