"""Prepare source lines used by asyncio's debug traceback collection."""

import linecache
import sys
from types import ModuleType


def warm_debug_source_cache() -> None:
    """Read loaded Python sources before asyncio debug tracing is monitored.

    Debug Future creation eagerly extracts source lines on Python 3.14. A cold
    linecache read can otherwise make the leak detector measure its own tracing
    I/O as application blocking. Keep this in synchronous fixture setup.
    """
    sources = {
        filename
        for module in tuple(sys.modules.values())
        if isinstance(module, ModuleType)
        and isinstance(filename := vars(module).get("__file__"), str)
        and filename.endswith(".py")
    }
    for filename in sources:
        linecache.getlines(filename)
