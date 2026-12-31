from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from lfx_bundles.stonebridge.stonebridge_channel import StonebridgeYouTubeChannelComponent
    from lfx_bundles.stonebridge.stonebridge_comments import StonebridgeYouTubeCommentsComponent
    from lfx_bundles.stonebridge.stonebridge_search import StonebridgeYouTubeSearchComponent
    from lfx_bundles.stonebridge.stonebridge_transcript import StonebridgeYouTubeTranscriptComponent
    from lfx_bundles.stonebridge.stonebridge_video_details import StonebridgeYouTubeVideoDetailsComponent

_dynamic_imports = {
    "StonebridgeYouTubeChannelComponent": "stonebridge_channel",
    "StonebridgeYouTubeCommentsComponent": "stonebridge_comments",
    "StonebridgeYouTubeSearchComponent": "stonebridge_search",
    "StonebridgeYouTubeTranscriptComponent": "stonebridge_transcript",
    "StonebridgeYouTubeVideoDetailsComponent": "stonebridge_video_details",
}

__all__ = [
    "StonebridgeYouTubeChannelComponent",
    "StonebridgeYouTubeCommentsComponent",
    "StonebridgeYouTubeSearchComponent",
    "StonebridgeYouTubeTranscriptComponent",
    "StonebridgeYouTubeVideoDetailsComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Stonebridge YouTube components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    spec = __spec__
    package = spec.parent if spec is not None else __name__
    try:
        result = import_mod(attr_name, _dynamic_imports[attr_name], package)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    return list(__all__)
