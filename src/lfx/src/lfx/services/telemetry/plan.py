"""Map outbound product telemetry to the property names the IBM tracking plan accepts.

The plan applied to the Langflow Segment sources keeps, per event, only the property names mapped to that event.
Any other name is removed before forwarding and the event still passes, so a value sent under it never reaches
Amplitude. ``PLAN_ACCEPTED`` lists the names seen passing on each event. Each ``PlanChange`` block says where one
group of payload names goes, and one reviewable change edits one block. Payload models keep their local aliases;
the mapping runs at send time.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

# Accepted on every event: one compact JSON string for values without an accepted name of the same meaning.
DATA_PROPERTY: Final = "data"
# Amplitude truncates string properties longer than this.
DATA_MAX_CHARS: Final = 1024

_COMMON_ACCEPTED: Final = frozenset(
    {
        "UT30",
        "productCode",
        "productCodeType",
        "productTitle",
        "productPlanName",
        "productPlanType",
        "instanceId",
        "subscriptionId",
        "object",
        "processType",
        "subProductTitle",
        "productVersion",
        "osName",
        "successFlag",
        DATA_PROPERTY,
    }
)

# Names the plan keeps, per event: each one was seen passing on its event in the Segment debugger (absent from
# context.protocols.omitted). Add a name only with that evidence: the test source keeps some names that production
# drops, such as a top-level osVersion on Started Process. The Desktop shell and the website send through their own
# clients and follow the same list; the website's UI Interaction names are listed here for that reason.
PLAN_ACCEPTED: Final[dict[str, frozenset[str]]] = {
    "Started Process": _COMMON_ACCEPTED | {"hostArchitecture"},
    "Ran Process": _COMMON_ACCEPTED | {"operationalId", "name", "action", "source", "saasProviderName", "tenantId"},
    "Ended Process": _COMMON_ACCEPTED | {"objectType", "category"},
    "UI Interaction": _COMMON_ACCEPTED
    | {"action", "name", "namespace", "label", "version", "location", "CTA", "elementId"},
}


@dataclass(frozen=True)
class PlanChange:
    """Where one group of payload names goes. A name sits in one block and in one set only."""

    # Payload name -> accepted name.
    renames: Mapping[str, str] = field(default_factory=dict)
    # Payload name -> key inside ``data``.
    data_keys: Mapping[str, str] = field(default_factory=dict)
    # Sent as identify traits, never as track properties.
    traits: frozenset[str] = frozenset()
    # Not sent.
    stopped: frozenset[str] = frozenset()
    # Still sent under its own name, which the plan drops.
    dropped: frozenset[str] = frozenset()


SUCCESS = PlanChange(dropped=frozenset({"componentSuccess", "playgroundSuccess", "deploymentSuccess", "success"}))

DURATIONS = PlanChange(
    dropped=frozenset(
        {"runSeconds", "playgroundSeconds", "componentSeconds", "deploymentSeconds", "ms", "loadTimeMs", "timeRunning"}
    )
)

RUN_IDS = PlanChange(dropped=frozenset({"runId", "playgroundRunId", "componentRunId"}))

NAMES = PlanChange(dropped=frozenset({"componentName", "tool", "componentId"}))

ERROR_FINGERPRINTS = PlanChange(dropped=frozenset({"stackTraceHash", "errorCode"}))

ARCHITECTURE = PlanChange(dropped=frozenset({"arch"}))

RUNTIME = PlanChange(
    dropped=frozenset({"platform", "python", "autoLogin", "cacheType", "backendOnly", "databaseDialect"})
)

COMPONENT_INDEX = PlanChange(
    dropped=frozenset({"indexSource", "numModules", "numComponents", "devMode", "filteredModules"})
)

RUN_TRIGGER = PlanChange(dropped=frozenset({"runIsWebhook", "playgroundComponentCount"}))

DEPLOYMENT = PlanChange(dropped=frozenset({"deploymentAction", "deploymentProvider", "wxoTenantId"}))

INTEGRATION = PlanChange(dropped=frozenset({"provider", "capability", "ownerKind", "principalKind"}))

COMPONENT_INPUTS = PlanChange(dropped=frozenset({"componentInputs", "chunkIndex", "totalChunks"}))

DUPLICATES = PlanChange(dropped=frozenset({"package", "version"}))

EMAIL = PlanChange(dropped=frozenset({"email"}))

PLAN_CHANGES: Final[tuple[PlanChange, ...]] = (
    SUCCESS,
    DURATIONS,
    RUN_IDS,
    NAMES,
    ERROR_FINGERPRINTS,
    ARCHITECTURE,
    RUNTIME,
    COMPONENT_INDEX,
    RUN_TRIGGER,
    DEPLOYMENT,
    INTEGRATION,
    COMPONENT_INPUTS,
    DUPLICATES,
    EMAIL,
)


def _merge_changes(changes: Iterable[PlanChange]) -> PlanChange:
    """Combine blocks into the one mapping applied at send time."""
    changes = tuple(changes)
    return PlanChange(
        renames={name: target for change in changes for name, target in change.renames.items()},
        data_keys={name: key for change in changes for name, key in change.data_keys.items()},
        traits=frozenset().union(*(change.traits for change in changes)),
        stopped=frozenset().union(*(change.stopped for change in changes)),
        dropped=frozenset().union(*(change.dropped for change in changes)),
    )


_PLAN: Final = _merge_changes(PLAN_CHANGES)


def to_plan_properties(properties: Mapping[str, Any], plan: PlanChange = _PLAN) -> dict[str, Any]:
    """Return the track properties for ``properties`` (payload names) under the names the plan keeps."""
    outbound: dict[str, Any] = {}
    data: dict[str, Any] = {}
    for key, value in properties.items():
        if key in plan.stopped or key in plan.traits:
            continue
        if key in plan.data_keys:
            data[plan.data_keys[key]] = value
        else:
            outbound[plan.renames.get(key, key)] = value
    if data:
        outbound[DATA_PROPERTY] = dump_data(data)
    return outbound


def identify_traits(properties: Mapping[str, Any], plan: PlanChange = _PLAN) -> dict[str, Any]:
    """Return the values of ``properties`` that travel as identify traits."""
    return {key: value for key, value in properties.items() if key in plan.traits}


def dump_data(data: Mapping[str, Any]) -> str:
    """Serialize ``data`` as compact JSON with sorted keys, at most ``DATA_MAX_CHARS`` long.

    When it does not fit, the longest string value is shortened, and a key without one is dropped, until it does.
    """
    text = _encode(data)
    while len(text) > DATA_MAX_CHARS:
        strings = {key: value for key, value in data.items() if isinstance(value, str) and value}
        if strings:
            key = max(strings, key=lambda k: len(strings[k]))
            available = DATA_MAX_CHARS - len(_encode({**data, key: ""}))
            data = {**data, key: _fit_json_prefix(strings[key], available)}
        else:
            longest = max(data, key=lambda k: len(_encode({k: data[k]})))
            data = {key: value for key, value in data.items() if key != longest}
        text = _encode(data)
    return text


def _fit_json_prefix(value: str, available: int) -> str:
    """Keep the longest prefix whose JSON escapes fit between the existing quotes."""
    low = 0
    high = min(len(value), available)
    while low < high:
        middle = (low + high + 1) // 2
        if len(_encode(value[:middle])) - 2 <= available:
            low = middle
        else:
            high = middle - 1
    return value[:low]


def _encode(data: Mapping[str, Any] | str) -> str:
    return json.dumps(data, separators=(",", ":"), sort_keys=True)
