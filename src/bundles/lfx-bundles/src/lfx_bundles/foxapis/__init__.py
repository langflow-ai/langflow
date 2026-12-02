from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .foxapis_company_snapshot import FoxAPIsCompanySnapshotComponent
    from .foxapis_enrich_person import FoxAPIsEnrichPersonComponent
    from .foxapis_executive_changes import FoxAPIsExecutiveChangesComponent
    from .foxapis_federal_contract_awards import FoxAPIsFederalContractAwardsComponent
    from .foxapis_find_work_email import FoxAPIsFindWorkEmailComponent
    from .foxapis_form_d_raises import FoxAPIsFormDRaisesComponent
    from .foxapis_layoffs import FoxAPIsLayoffsComponent

_dynamic_imports = {
    "FoxAPIsEnrichPersonComponent": "foxapis_enrich_person",
    "FoxAPIsFindWorkEmailComponent": "foxapis_find_work_email",
    "FoxAPIsCompanySnapshotComponent": "foxapis_company_snapshot",
    "FoxAPIsFormDRaisesComponent": "foxapis_form_d_raises",
    "FoxAPIsLayoffsComponent": "foxapis_layoffs",
    "FoxAPIsExecutiveChangesComponent": "foxapis_executive_changes",
    "FoxAPIsFederalContractAwardsComponent": "foxapis_federal_contract_awards",
}

__all__ = [
    "FoxAPIsEnrichPersonComponent",
    "FoxAPIsFindWorkEmailComponent",
    "FoxAPIsCompanySnapshotComponent",
    "FoxAPIsFormDRaisesComponent",
    "FoxAPIsLayoffsComponent",
    "FoxAPIsExecutiveChangesComponent",
    "FoxAPIsFederalContractAwardsComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import FoxAPIs components on attribute access."""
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
