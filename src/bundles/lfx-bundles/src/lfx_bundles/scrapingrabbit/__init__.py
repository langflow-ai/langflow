from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .scrapingrabbit_amazon_product import ScrapingRabbitAmazonProductComponent
    from .scrapingrabbit_api_request import ScrapingRabbitAPIRequestComponent
    from .scrapingrabbit_google_maps import ScrapingRabbitGoogleMapsComponent
    from .scrapingrabbit_social_profile import ScrapingRabbitSocialProfileComponent
    from .scrapingrabbit_youtube_transcript import ScrapingRabbitYouTubeTranscriptComponent

_dynamic_imports = {
    "ScrapingRabbitAPIRequestComponent": "scrapingrabbit_api_request",
    "ScrapingRabbitAmazonProductComponent": "scrapingrabbit_amazon_product",
    "ScrapingRabbitGoogleMapsComponent": "scrapingrabbit_google_maps",
    "ScrapingRabbitSocialProfileComponent": "scrapingrabbit_social_profile",
    "ScrapingRabbitYouTubeTranscriptComponent": "scrapingrabbit_youtube_transcript",
}

__all__ = [
    "ScrapingRabbitAPIRequestComponent",
    "ScrapingRabbitAmazonProductComponent",
    "ScrapingRabbitGoogleMapsComponent",
    "ScrapingRabbitSocialProfileComponent",
    "ScrapingRabbitYouTubeTranscriptComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import ScrapingRabbit components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        result = import_mod(attr_name, _dynamic_imports[attr_name], __name__)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    return list(__all__)
