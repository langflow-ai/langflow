"""Measure component type alias computation in extension migration, without timing assertions.

Run from the repository root with ``uv run --no-sync python scripts/benchmark/extension_migration.py``.
"""

import copy
from statistics import median
from time import perf_counter
from unittest.mock import patch

import lfx.utils.component_aliases as ca
from lfx.extension.migration.loader import load_migration_table
from lfx.extension.migration.rewrite import _known_current_types_from_index, migrate_flow_payload
from lfx.interface.components import component_cache


def main():
    # Build a simulated registry with 30 categories and 210 components.
    simulated_registry = {
        f"category_{cat}": {
            f"Component_{cat}_{comp}": {
                "display_name": f"Component {cat} {comp}",
                "name": f"Component_{cat}_{comp}",
            }
            for comp in range(7)
        }
        for cat in range(30)
    }

    # Total simulated components = 210
    total_components = sum(len(c) for c in simulated_registry.values())

    component_cache.all_types_dict = simulated_registry
    component_cache.all_types_ready = True

    payload = {
        "data": {
            "nodes": [
                {
                    "id": f"node-{i}",
                    "data": {
                        "id": f"node-{i}",
                        "type": f"Component_0_{i % 7}",
                        "node": {"template": {}},
                    },
                }
                for i in range(20)
            ],
            "edges": [],
        }
    }

    call_count = 0
    orig_fn = ca.get_component_type_aliases

    def count_alias_calls(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return orig_fn(*args, **kwargs)

    load_migration_table()
    _known_current_types_from_index()

    def measure():
        nonlocal call_count
        sample = copy.deepcopy(payload)
        call_count = 0
        start = perf_counter()
        migrate_flow_payload(sample)
        return (perf_counter() - start) * 1000, call_count

    cold_samples = []
    warm_samples = []
    with patch.object(ca, "get_component_type_aliases", new=count_alias_calls):
        for _ in range(15):
            component_cache.known_type_aliases = None
            cold_duration, cold_calls = measure()
            warm_duration, warm_calls = measure()
            if cold_calls != total_components or warm_calls != 0:
                msg = f"Unexpected alias call counts (cold={cold_calls}, warm={warm_calls})"
                raise AssertionError(msg)
            cold_samples.append(cold_duration)
            warm_samples.append(warm_duration)

    print(
        f"registry_components={total_components} "
        f"cold_alias_calls={total_components} "
        f"warm_alias_calls=0 "
        f"cold_median_ms={median(cold_samples):.3f} "
        f"warm_median_ms={median(warm_samples):.3f}"
    )
    print(f"cold_samples_ms={[round(sample, 3) for sample in cold_samples]}")
    print(f"warm_samples_ms={[round(sample, 3) for sample in warm_samples]}")


if __name__ == "__main__":
    main()
