"""Tests for the flow-deserializer rewrite hook."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from lfx.extension.migration import rewrite
from lfx.extension.migration.rewrite import migrate_flow_payload
from lfx.extension.migration.schema import (
    AmbiguousBareName,
    MigrationEntry,
    MigrationTable,
)
from lfx.interface import components as components_module


def _node(node_id: str, type_value: str) -> dict:
    """Build a minimal saved-flow node skeleton for testing."""
    return {
        "id": node_id,
        "type": "genericNode",
        "data": {
            "id": node_id,
            "type": type_value,
            "node": {"template": {}},
        },
    }


def _note_node(node_id: str) -> dict:
    """Build a note node that still carries a data.type value."""
    return {
        "id": node_id,
        "type": "noteNode",
        "data": {
            "id": node_id,
            "type": "note",
            "node": {"template": {}},
        },
    }


def _payload(*nodes: dict) -> dict:
    return {"data": {"nodes": list(nodes), "edges": []}}


@pytest.fixture
def table() -> MigrationTable:
    return MigrationTable(
        schema_version=1,
        entries=[
            MigrationEntry(
                bare_class_name="OpenAIEmbeddings",
                target="ext:openai:OpenAIEmbeddings@official",
                added_in="1.10.0",
            ),
            MigrationEntry(
                import_path="langflow.components.openai.OpenAIEmbeddings",
                target="ext:openai:OpenAIEmbeddings@official",
                added_in="1.10.0",
            ),
            MigrationEntry(
                legacy_slot="ext:openai:OpenAIEmbeddings@official-pre-a",
                target="ext:openai:OpenAIEmbeddings@official",
                added_in="1.10.0",
            ),
            MigrationEntry(
                bare_class_name="MergeDataComponent",
                target="ext:utilities:MergeDataComponent@official",
                added_in="1.10.0",
            ),
        ],
    )


@pytest.mark.unit
def test_rewrites_bare_class_name(table: MigrationTable) -> None:
    payload = _payload(_node("OpenAIEmbeddings-1", "OpenAIEmbeddings"))
    report = migrate_flow_payload(payload, table=table)
    assert report.rewritten_count == 1
    assert payload["data"]["nodes"][0]["data"]["type"] == "ext:openai:OpenAIEmbeddings@official"
    [record] = report.records
    assert record.outcome == "rewritten"
    assert record.legacy_form_kind == "bare_class_name"
    assert record.new_value == "ext:openai:OpenAIEmbeddings@official"


@pytest.mark.unit
def test_rewrites_import_path(table: MigrationTable) -> None:
    payload = _payload(_node("X-1", "langflow.components.openai.OpenAIEmbeddings"))
    report = migrate_flow_payload(payload, table=table)
    assert report.rewritten_count == 1
    assert payload["data"]["nodes"][0]["data"]["type"] == "ext:openai:OpenAIEmbeddings@official"
    assert report.records[0].legacy_form_kind == "import_path"


@pytest.mark.unit
def test_rewrites_pre_phase_a_slot(table: MigrationTable) -> None:
    payload = _payload(_node("X-1", "ext:openai:OpenAIEmbeddings@official-pre-a"))
    report = migrate_flow_payload(payload, table=table)
    assert report.rewritten_count == 1
    assert payload["data"]["nodes"][0]["data"]["type"] == "ext:openai:OpenAIEmbeddings@official"
    assert report.records[0].legacy_form_kind == "legacy_slot"


@pytest.mark.unit
def test_rewrites_every_known_reference_in_one_pass(table: MigrationTable) -> None:
    payload = _payload(
        _node("a", "OpenAIEmbeddings"),
        _node("b", "langflow.components.openai.OpenAIEmbeddings"),
        _node("c", "ext:openai:OpenAIEmbeddings@official-pre-a"),
        _node("d", "MergeDataComponent"),
    )
    report = migrate_flow_payload(payload, table=table)
    assert report.rewritten_count == 4
    new_types = [n["data"]["type"] for n in payload["data"]["nodes"]]
    assert new_types == [
        "ext:openai:OpenAIEmbeddings@official",
        "ext:openai:OpenAIEmbeddings@official",
        "ext:openai:OpenAIEmbeddings@official",
        "ext:utilities:MergeDataComponent@official",
    ]


@pytest.mark.unit
def test_already_canonical_left_alone(table: MigrationTable) -> None:
    payload = _payload(_node("x", "ext:openai:OpenAIEmbeddings@official"))
    report = migrate_flow_payload(payload, table=table)
    assert report.rewritten_count == 0
    assert report.records[0].outcome == "already_canonical"
    assert payload["data"]["nodes"][0]["data"]["type"] == "ext:openai:OpenAIEmbeddings@official"


@pytest.mark.unit
@pytest.mark.parametrize(
    "type_value",
    [
        "Prompt",
        "ChatOutput",
        "ParserComponent",
        "URLComponent",
        "LanguageModelComponent",
    ],
)
def test_known_current_components_left_alone_without_errors(table: MigrationTable, type_value: str) -> None:
    payload = _payload(_node(f"{type_value}-1", type_value))
    known_current_types = {
        "Prompt",
        "ChatOutput",
        "ParserComponent",
        "URLComponent",
        "LanguageModelComponent",
    }

    report = migrate_flow_payload(payload, table=table, known_current_types=known_current_types)

    assert report.rewritten_count == 0
    assert report.errors == []
    [record] = report.records
    assert record.outcome == "known_current_component"
    assert record.error is None
    assert payload["data"]["nodes"][0]["data"]["type"] == type_value


@pytest.mark.unit
def test_note_node_with_data_type_is_skipped(table: MigrationTable) -> None:
    payload = _payload(_note_node("note-1"))

    report = migrate_flow_payload(payload, table=table, known_current_types=set())

    assert report.records == []
    assert report.errors == []
    assert payload["data"]["nodes"][0]["data"]["type"] == "note"


@pytest.mark.unit
def test_migration_table_entry_wins_over_known_current_type(table: MigrationTable) -> None:
    payload = _payload(_node("OpenAIEmbeddings-1", "OpenAIEmbeddings"))

    report = migrate_flow_payload(payload, table=table, known_current_types={"OpenAIEmbeddings"})

    assert report.rewritten_count == 1
    assert report.errors == []
    [record] = report.records
    assert record.outcome == "rewritten"
    assert payload["data"]["nodes"][0]["data"]["type"] == "ext:openai:OpenAIEmbeddings@official"


@pytest.mark.unit
def test_bundled_index_alias_suppresses_current_component_noise() -> None:
    payload = _payload(_node("Prompt-1", "Prompt"))
    table = MigrationTable(schema_version=1, entries=[])

    report = migrate_flow_payload(payload, table=table)

    assert report.rewritten_count == 0
    assert report.errors == []
    [record] = report.records
    assert record.outcome == "known_current_component"
    assert payload["data"]["nodes"][0]["data"]["type"] == "Prompt"


@pytest.mark.unit
def test_loaded_component_cache_suppresses_current_component_noise(live_component_cache) -> None:
    payload = _payload(_node("CustomCurrent-1", "CustomCurrent"))
    table = MigrationTable(schema_version=1, entries=[])
    live_component_cache.all_types_dict = {"custom": {"CustomCurrent": {"display_name": "Custom Current"}}}
    live_component_cache.all_types_ready = True

    report = migrate_flow_payload(payload, table=table)

    assert report.rewritten_count == 0
    assert report.errors == []
    [record] = report.records
    assert record.outcome == "known_current_component"
    assert payload["data"]["nodes"][0]["data"]["type"] == "CustomCurrent"


@pytest.mark.unit
def test_unmapped_reference_emits_typed_error_with_suggestion(table: MigrationTable) -> None:
    # A near-miss on an existing entry: should produce a close-match hint.
    payload = _payload(_node("x", "OpenAIEmbedding"))  # missing trailing 's'
    report = migrate_flow_payload(payload, table=table)
    assert report.rewritten_count == 0
    [record] = report.records
    assert record.outcome == "unmapped"
    assert record.error is not None
    assert record.error.code == "component-not-found-with-hint"
    assert "OpenAIEmbeddings" in record.error.hint
    # Flow load should NOT crash; node retains its original type.
    assert payload["data"]["nodes"][0]["data"]["type"] == "OpenAIEmbedding"


@pytest.mark.unit
def test_unmapped_with_no_close_match_falls_back_to_generic_hint(table: MigrationTable) -> None:
    payload = _payload(_node("x", "TotallyUnrelatedSymbol"))
    report = migrate_flow_payload(payload, table=table)
    [record] = report.records
    assert record.outcome == "unmapped"
    assert record.error is not None
    assert "No close match" in record.error.hint


@pytest.mark.unit
def test_cross_bucket_ambiguity_emits_component_name_ambiguous() -> None:
    """Two buckets matching the same string -> ``component-name-ambiguous``."""
    # Build two entries that share a literal string across buckets.  We use
    # ``model_construct`` to bypass the table-level uniqueness check; the
    # entries themselves are individually valid.
    e_bare = MigrationEntry(
        bare_class_name="ConflictedName",
        target="ext:bundle_a:ConflictedName@official",
        added_in="1.10.0",
    )
    # Build the import_path entry such that its import_path equals the bare
    # name above.  The per-entry validator requires at least one dot in the
    # import path, so we cheat by mutating the frozen instance's slot after
    # construction; the table-level uniqueness check is bypassed via
    # ``model_construct``.
    e_imp = MigrationEntry(
        import_path="x.ConflictedName",
        target="ext:bundle_b:ConflictedName@official",
        added_in="1.10.0",
    )
    object.__setattr__(e_imp, "import_path", "ConflictedName")

    table = MigrationTable.model_construct(schema_version=1, entries=[e_bare, e_imp])
    payload = _payload(_node("z", "ConflictedName"))
    report = migrate_flow_payload(payload, table=table)
    [record] = report.records
    assert record.outcome == "ambiguous"
    assert record.error is not None
    assert record.error.code == "component-name-ambiguous"
    # Original node value is left intact -- we never silently load into
    # the wrong bundle.
    assert payload["data"]["nodes"][0]["data"]["type"] == "ConflictedName"


@pytest.mark.unit
def test_ambiguous_bare_name_surfaces_component_name_ambiguous() -> None:
    """A bare name registered as ambiguous emits the typed code, not "not-found".

    Without this code path, an ambiguous bare class (e.g. ``MergeDataComponent``
    living in both ``processing`` and ``deactivated``) would have no
    auto-rewrite entry (CI rejects ambiguous bare-name entries) and would
    fall through to ``component-not-found-with-hint``, which loses the
    "you have to choose" semantics.
    """
    table = MigrationTable(
        schema_version=1,
        entries=[],
        ambiguous_bare_names=[
            AmbiguousBareName(
                name="MergeDataComponent",
                candidates=[
                    "ext:processing:MergeDataComponent@official",
                    "ext:deactivated:MergeDataComponent@official",
                ],
                added_in="1.10.0",
            ),
        ],
    )

    payload = _payload(_node("n1", "MergeDataComponent"))
    report = migrate_flow_payload(payload, table=table, known_current_types={"MergeDataComponent"})

    [record] = report.records
    assert record.outcome == "ambiguous"
    assert record.error is not None
    assert record.error.code == "component-name-ambiguous"
    # Both candidate targets must appear in the message verbatim so the
    # operator can pick one.
    assert "ext:processing:MergeDataComponent@official" in record.error.message
    assert "ext:deactivated:MergeDataComponent@official" in record.error.message
    # Original node value is left intact -- we never silently load into the
    # wrong bundle.
    assert payload["data"]["nodes"][0]["data"]["type"] == "MergeDataComponent"


@pytest.mark.unit
def test_unambiguous_bare_name_still_rewrites_with_ambiguous_list_present() -> None:
    """A bare name in entries wins over the ambiguity list of *other* names.

    Regression guard: the ambiguity check must not short-circuit the
    happy-path rewrite for an unrelated bare name.
    """
    table = MigrationTable(
        schema_version=1,
        entries=[
            MigrationEntry(
                bare_class_name="OpenAIEmbeddings",
                target="ext:openai:OpenAIEmbeddings@official",
                added_in="1.10.0",
            ),
        ],
        ambiguous_bare_names=[
            AmbiguousBareName(
                name="MergeDataComponent",
                candidates=[
                    "ext:processing:MergeDataComponent@official",
                    "ext:deactivated:MergeDataComponent@official",
                ],
                added_in="1.10.0",
            ),
        ],
    )

    payload = _payload(_node("n1", "OpenAIEmbeddings"))
    report = migrate_flow_payload(payload, table=table)

    assert report.rewritten_count == 1
    assert payload["data"]["nodes"][0]["data"]["type"] == "ext:openai:OpenAIEmbeddings@official"


@pytest.mark.unit
def test_payload_without_data_wrapper(table: MigrationTable) -> None:
    """``Graph.from_payload`` accepts both shapes; the rewriter must too."""
    payload = {"nodes": [_node("x", "OpenAIEmbeddings")], "edges": []}
    report = migrate_flow_payload(payload, table=table)
    assert report.rewritten_count == 1
    assert payload["nodes"][0]["data"]["type"] == "ext:openai:OpenAIEmbeddings@official"


@pytest.mark.unit
def test_malformed_node_skipped_silently(table: MigrationTable) -> None:
    """Note nodes / non-component shapes have no ``data.type`` -- skip them."""
    payload = {
        "data": {
            "nodes": [
                "not a dict",
                {"id": "x", "type": "noteNode"},  # no data
                {"id": "y", "data": "not a dict"},
                {"id": "z", "data": {"id": "z"}},  # no type
                _node("ok", "OpenAIEmbeddings"),
            ],
            "edges": [],
        }
    }
    report = migrate_flow_payload(payload, table=table)
    # Only the 'ok' node was visited.
    assert len(report.records) == 1
    assert report.records[0].outcome == "rewritten"


@pytest.mark.unit
def test_non_dict_payload_raises_type_error(table: MigrationTable) -> None:
    with pytest.raises(TypeError):
        migrate_flow_payload([], table=table)  # type: ignore[arg-type]


@pytest.mark.unit
def test_idempotent_when_run_twice(table: MigrationTable) -> None:
    payload = _payload(_node("x", "OpenAIEmbeddings"))
    first = migrate_flow_payload(payload, table=table)
    second = migrate_flow_payload(payload, table=table)
    assert first.rewritten_count == 1
    assert second.rewritten_count == 0
    assert second.records[0].outcome == "already_canonical"


@pytest.fixture
def live_component_cache(monkeypatch: pytest.MonkeyPatch) -> components_module.ComponentCache:
    cache = components_module.ComponentCache()
    monkeypatch.setattr(components_module, "component_cache", cache)
    return cache


@pytest.mark.unit
def test_loaded_component_cache_reuses_derived_aliases(live_component_cache) -> None:
    cache = live_component_cache
    cache.all_types_dict = {"custom": {"CustomCurrent": {"display_name": "Custom Current"}}}
    cache.all_types_ready = True
    payload = _payload(_node("CustomCurrent-1", "CustomCurrent"))
    table = MigrationTable(schema_version=1, entries=[])

    first = migrate_flow_payload(payload, table=table)
    cached = cache.known_type_aliases
    assert cached is not None
    assert cached[0] is cache.all_types_dict
    assert first.records[0].outcome == "known_current_component"

    second = migrate_flow_payload(payload, table=table)
    assert second.records[0].outcome == "known_current_component"
    assert cache.known_type_aliases is cached


@pytest.mark.unit
def test_component_cache_aliases_follow_registry_identity(live_component_cache) -> None:
    cache = live_component_cache
    cache.all_types_ready = True
    cache.all_types_dict = {"custom": {"OldComp": {}}}
    assert rewrite._known_current_types_from_cache() == frozenset({"OldComp"})

    cache.all_types_dict = {"custom": {"NewComp": {}}}
    assert rewrite._known_current_types_from_cache() == frozenset({"NewComp"})

    cache.all_types_dict = None
    assert rewrite._known_current_types_from_cache() == frozenset()
    assert cache.known_type_aliases is None


@pytest.mark.unit
def test_component_cache_invalidates_on_bundle_publication(live_component_cache) -> None:
    cache = live_component_cache
    cache.all_types_dict = {"initial": {"Comp1": {}}}
    cache.all_types_ready = True
    assert rewrite._known_current_types_from_cache() == frozenset({"Comp1"})

    components_module._publish_bundle_cache("new_bundle", {"Comp2": {}})
    assert cache.known_type_aliases is None
    assert rewrite._known_current_types_from_cache() == frozenset({"Comp1", "Comp2"})


@pytest.mark.unit
async def test_component_cache_invalidates_on_lazy_hydration(
    live_component_cache, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = live_component_cache
    registry = {"cat_lazy": {"LazyComp": {"display_name": "Lazy Component", "lazy_loaded": True}}}
    cache.all_types_dict = registry
    cache.all_types_ready = True
    assert "HydratedAlias" not in rewrite._known_current_types_from_cache()

    monkeypatch.setattr(
        components_module,
        "load_single_component",
        AsyncMock(return_value={"display_name": "Lazy Component", "name": "HydratedAlias"}),
    )
    settings = SimpleNamespace(settings=SimpleNamespace(components_path=[]))
    await components_module.ensure_component_loaded("cat_lazy", "LazyComp", settings)

    assert cache.all_types_dict is registry
    assert cache.known_type_aliases is None
    assert "HydratedAlias" in rewrite._known_current_types_from_cache()


@pytest.fixture
def component_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(components_module, "_determine_loading_strategy", AsyncMock(return_value={}))
    monkeypatch.setattr(components_module, "import_extension_components", AsyncMock(return_value={}))


@pytest.mark.unit
@pytest.mark.usefixtures("component_discovery")
async def test_component_cache_invalidates_on_initial_publication(
    live_component_cache, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = live_component_cache
    cache.all_types_dict = {"custom": {"PartialComp": {}}}
    assert rewrite._known_current_types_from_cache() == frozenset({"PartialComp"})
    monkeypatch.setattr(
        components_module,
        "import_langflow_components",
        AsyncMock(return_value={"components": {"custom": {"NewComp": {}}}}),
    )
    initialization_future = Future()
    cache.initialization_future = initialization_future

    await components_module._initialize_component_cache(cache, SimpleNamespace(), None, initialization_future)

    assert initialization_future.result() is cache.all_types_dict
    assert cache.all_types_ready
    assert cache.known_type_aliases is None
    assert rewrite._known_current_types_from_cache() == frozenset({"NewComp"})


@pytest.mark.unit
@pytest.mark.usefixtures("component_discovery")
async def test_component_cache_invalidates_on_reset(live_component_cache, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = live_component_cache
    cache.all_types_dict = {"custom": {"PartialComp": {}}}
    assert rewrite._known_current_types_from_cache() == frozenset({"PartialComp"})

    async def load_builtins(*_args):
        assert cache.all_types_dict is None
        assert cache.known_type_aliases is None
        return {"components": {"custom": {"NewComp": {}}}}

    monkeypatch.setattr(components_module, "import_langflow_components", load_builtins)
    await components_module.get_and_cache_all_types_dict(SimpleNamespace())
    assert rewrite._known_current_types_from_cache() == frozenset({"NewComp"})


@pytest.mark.unit
def test_alias_derivation_holds_registry_lock(live_component_cache) -> None:
    cache = live_component_cache

    def try_registry_lock() -> bool:
        if cache.state_lock.acquire(blocking=False):
            cache.state_lock.release()
            return True
        return False

    with ThreadPoolExecutor(max_workers=1) as worker:

        class Registry(dict):
            def values(self):
                # Hydration takes this same lock. Probe it from a different thread
                # while derivation is still traversing the registry.
                assert not worker.submit(try_registry_lock).result(timeout=2)
                return super().values()

        cache.all_types_dict = Registry(custom={"Comp1": {}})
        cache.all_types_ready = True
        assert rewrite._known_current_types_from_cache() == frozenset({"Comp1"})


@pytest.mark.unit
def test_known_current_types_explicit_argument_bypasses_cache() -> None:
    """An explicitly passed known_current_types is preserved and does not use component_cache."""
    payload = _payload(_node("c1", "ExplicitCustom"))
    table = MigrationTable(schema_version=1, entries=[])

    report = migrate_flow_payload(payload, table=table, known_current_types=frozenset({"ExplicitCustom"}))
    assert report.rewritten_count == 0
    assert report.records[0].outcome == "known_current_component"


@pytest.mark.unit
def test_aliases_for_empty_registry(live_component_cache) -> None:
    cache = live_component_cache
    assert rewrite._known_current_types_from_cache() == frozenset()

    cache.all_types_dict = {}
    assert rewrite._known_current_types_from_cache() == frozenset()
    assert cache.known_type_aliases is None

    cache.all_types_ready = True
    assert rewrite._known_current_types_from_cache() == frozenset()
    assert cache.known_type_aliases == ({}, frozenset())
