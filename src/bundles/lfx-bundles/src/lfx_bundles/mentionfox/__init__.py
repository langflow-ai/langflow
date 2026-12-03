from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .mentionfox_compare_people import MentionFoxComparePeopleComponent
    from .mentionfox_dossier import MentionFoxDossierComponent
    from .mentionfox_draft_follow_up import MentionFoxDraftFollowUpComponent
    from .mentionfox_enrich_person import MentionFoxEnrichPersonComponent
    from .mentionfox_find_buyers_now import MentionFoxFindBuyersNowComponent
    from .mentionfox_order_full_report import MentionFoxOrderFullReportComponent
    from .mentionfox_recent_research import MentionFoxRecentResearchComponent
    from .mentionfox_scan_for_mentions import MentionFoxScanForMentionsComponent
    from .mentionfox_snapshot import MentionFoxSnapshotComponent
    from .mentionfox_source_check import MentionFoxSourceCheckComponent

_dynamic_imports = {
    "MentionFoxSourceCheckComponent": "mentionfox_source_check",
    "MentionFoxSnapshotComponent": "mentionfox_snapshot",
    "MentionFoxOrderFullReportComponent": "mentionfox_order_full_report",
    "MentionFoxEnrichPersonComponent": "mentionfox_enrich_person",
    "MentionFoxDossierComponent": "mentionfox_dossier",
    "MentionFoxComparePeopleComponent": "mentionfox_compare_people",
    "MentionFoxFindBuyersNowComponent": "mentionfox_find_buyers_now",
    "MentionFoxScanForMentionsComponent": "mentionfox_scan_for_mentions",
    "MentionFoxRecentResearchComponent": "mentionfox_recent_research",
    "MentionFoxDraftFollowUpComponent": "mentionfox_draft_follow_up",
}

__all__ = [
    "MentionFoxComparePeopleComponent",
    "MentionFoxDossierComponent",
    "MentionFoxDraftFollowUpComponent",
    "MentionFoxEnrichPersonComponent",
    "MentionFoxFindBuyersNowComponent",
    "MentionFoxOrderFullReportComponent",
    "MentionFoxRecentResearchComponent",
    "MentionFoxScanForMentionsComponent",
    "MentionFoxSnapshotComponent",
    "MentionFoxSourceCheckComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import MentionFox components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        result = import_mod(attr_name, _dynamic_imports[attr_name], __spec__.parent)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    return list(__all__)
