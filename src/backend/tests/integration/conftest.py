import pytest

from tests.debug_source_cache import warm_debug_source_cache


@pytest.fixture(autouse=True)
def _start_app(client):
    pass


@pytest.fixture(autouse=True)
def _warm_pyleak_debug_sources(_start_app, request):
    """Keep cold traceback-source I/O outside pyleak's monitored test body."""
    marker = request.node.get_closest_marker("no_leaks")
    if (
        marker is not None
        and marker.kwargs.get("tasks", True)
        and marker.kwargs.get("blocking", True)
        and marker.kwargs.get("enable_task_creation_tracking", False)
    ):
        warm_debug_source_cache()


def pytest_configure(config):
    config.addinivalue_line("markers", "no_leaks: detect asyncio task leaks, thread leaks, and event loop blocking")
