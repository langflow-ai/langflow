from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .importly_download import ImportlyDownloadComponent
    from .importly_metadata import ImportlyMetadataComponent
    from .importly_transcribe import ImportlyTranscribeComponent

_dynamic_imports = {
    "ImportlyDownloadComponent": "importly_download",
    "ImportlyMetadataComponent": "importly_metadata",
    "ImportlyTranscribeComponent": "importly_transcribe",
}

__all__ = [
    "ImportlyDownloadComponent",
    "ImportlyMetadataComponent",
    "ImportlyTranscribeComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Importly components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        # Bind the module spec to a local so the type checker can narrow it;
        # `ty` will not narrow the module-global `__spec__` inside a function.
        spec = __spec__
        package = spec.parent if spec is not None else __name__
        result = import_mod(attr_name, _dynamic_imports[attr_name], package)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    return list(__all__)
