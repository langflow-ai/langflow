"""The checked-in component index must list every component the tree exposes.

``/api/v1/all`` is served from ``lfx/_assets/component_index.json`` unless ``LFX_DEV``
is set, so a component added to the tree without regenerating that file does not exist
for any user: it is absent from the sidebar and from the component list the editor
loads. ``test_build_component_index.py`` covers the builder script; this covers the
artifact the builder is supposed to have left behind.

A failure here is fixed by running ``make build_component_index`` and committing the
result, not by changing this test.
"""

import pytest
from lfx.interface.components import _load_components_dynamically, _read_component_index

REBUILD_HINT = "Run `make build_component_index` and commit src/lfx/src/lfx/_assets/component_index.json."


@pytest.fixture
def _index_build_env(monkeypatch):
    """Discover components the way ``make build_component_index`` does.

    That target sets ``LFX_DEV=1``; without it some modules are skipped and the
    comparison would be against a smaller tree than the index was built from.
    """
    monkeypatch.setenv("LFX_DEV", "1")


@pytest.mark.usefixtures("_index_build_env")
async def test_should_list_every_component_in_the_tree_in_the_checked_in_index():
    discovered = await _load_components_dynamically(target_modules=None, parallel=True)
    on_disk = {(category, name) for category, components in discovered.items() for name in components}
    assert on_disk, "component discovery found nothing, so this test would pass vacuously"

    index = _read_component_index()
    assert index is not None, (
        f"lfx rejected the checked-in component index (version or sha256 mismatch). {REBUILD_HINT}"
    )

    indexed = {(category, name) for category, components in index["entries"] for name in components}
    missing = sorted(on_disk - indexed)
    assert not missing, f"Components exist in the tree but not in the component index: {missing}. {REBUILD_HINT}"


@pytest.mark.usefixtures("_index_build_env")
async def test_should_not_keep_a_component_in_the_index_that_left_the_tree():
    """A stale entry is served too: the sidebar would offer a component that cannot be built."""
    discovered = await _load_components_dynamically(target_modules=None, parallel=True)
    on_disk = {(category, name) for category, components in discovered.items() for name in components}

    indexed = {(category, name) for category, components in _read_component_index()["entries"] for name in components}
    stale = sorted(indexed - on_disk)
    assert not stale, f"Component index lists components that are no longer in the tree: {stale}. {REBUILD_HINT}"


def test_should_count_the_components_it_actually_lists():
    """The counts are metadata, not derived at read time; a hand-edited index must not drift."""
    index = _read_component_index()
    assert index is not None

    entries = index["entries"]
    listed = sum(len(components) for _, components in entries)
    assert index["metadata"] == {"num_modules": len(entries), "num_components": listed}


def test_should_reject_an_index_whose_contents_were_tampered_with(tmp_path):
    """The guard above trusts ``_read_component_index``; this is the proof it checks the hash."""
    import orjson

    index = _read_component_index()
    index["entries"][0][1]["TamperedComponent"] = {"display_name": "Tampered", "metadata": {}}
    tampered = tmp_path / "component_index.json"
    tampered.write_bytes(orjson.dumps(index, option=orjson.OPT_SORT_KEYS | orjson.OPT_INDENT_2))

    assert _read_component_index(str(tampered)) is None
