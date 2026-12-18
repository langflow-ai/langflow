"""Unit tests for MB/KB dependency resolution in the project-artifact builder.

Covers the feature's core (`_collect_dependency_refs`, `_resolve_dependencies`) and the
C1 defense-in-depth secret scrub (`_scrub_backend_config`). These are targeted unit tests
against the private helpers so they don't have to thread the full `build_project_artifact`
mock sequence.
"""

from __future__ import annotations

import io
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from langflow.services.deployment_artifacts.builder import (
    ProjectArtifactError,
    ProjectArtifactLimits,
    _build_archive,
    _collect_dependency_refs,
    _FlowSnapshot,
    _resolve_dependencies,
    _scrub_backend_config,
    _validated_backend_config,
)

# Fake, non-functional fixture values (not real credentials): one variable-NAME pointer
# that must survive scrubbing, and one raw secret that must be stripped.
_KEY_VAR_NAME = "CHROMA_API_KEY"  # pragma: allowlist secret
_RAW_SECRET = "sk-RAWLEAK"  # noqa: S105  # pragma: allowlist secret


def _exec_result(rows):
    result = MagicMock()
    result.all.return_value = rows
    return result


# --- C1: backend_config secret scrub -----------------------------------------


def test_scrub_backend_config_keeps_routing_and_variable_name_pointers():
    cfg = {"mode": "cloud", "api_key_variable": _KEY_VAR_NAME, "tenant_variable": "CHROMA_TENANT"}
    # variable-NAME pointers + routing are non-secret and must survive verbatim
    assert _scrub_backend_config(cfg) == cfg


@pytest.mark.parametrize(
    ("cfg", "name_key"),
    [
        ({"mode": "cloud", "collection_name": "docs", "collection_name_origin": "legacy_kb_name"}, "collection_name"),
        ({"index_name": "docs", "index_name_origin": "legacy_kb_name"}, "index_name"),
    ],
)
def test_scrub_backend_config_keeps_pinned_storage_names(cfg, name_key):
    # A knowledge base pinned to its pre-scoping storage must deploy pointing at it.
    scrubbed = _scrub_backend_config(cfg)
    assert scrubbed[name_key] == "docs"
    assert f"{name_key}_origin" not in scrubbed


@pytest.mark.parametrize(
    "secret_key",
    ["api_key", "apikey", "password", "auth_token", "connection_string", "db_secret", "private_key"],
)
def test_scrub_backend_config_strips_inlined_raw_secret(secret_key):
    scrubbed = _scrub_backend_config({"mode": "cloud", secret_key: _RAW_SECRET})
    assert scrubbed == {"mode": "cloud"}
    assert _RAW_SECRET not in json.dumps(scrubbed)


def test_scrub_backend_config_handles_non_dict():
    assert _scrub_backend_config(None) == {}
    assert _scrub_backend_config("not-a-dict") == {}


def test_scrub_backend_config_drops_unknown_nested_values():
    cfg = {
        "mode": "cloud",
        "cloud_host": "api.trychroma.com",
        "metadata": {"auth": {"token": _RAW_SECRET}},
        "notes": ["safe-looking", {"password": _RAW_SECRET}],
    }

    scrubbed = _scrub_backend_config(cfg)

    assert scrubbed == {"mode": "cloud", "cloud_host": "api.trychroma.com"}
    assert _RAW_SECRET not in json.dumps(scrubbed)


def test_mongodb_routing_keys_survive_the_scrub():
    cfg = {
        "uri_variable": "TEAM_ATLAS_URI",
        "db_name_variable": "TEAM_ATLAS_DB",
        "similarity": "dotProduct",
        "collection_name": "ops_managed_docs",
    }
    assert _scrub_backend_config(cfg) == cfg
    # Strict packaging accepts the same config: every key is a routing key or a variable name.
    assert _validated_backend_config("mongodb", cfg, resource_kind="Knowledge Base", strict=True) == ("mongodb", cfg)


@pytest.mark.parametrize("key", ["uri", "connection_string", "mongodb_uri", "url"])
def test_an_inline_atlas_connection_string_never_reaches_the_package(key):
    uri = f"mongodb+srv://lf:{_RAW_SECRET}@cluster0.example.mongodb.net/"
    cfg = {"uri_variable": "MONGODB_ATLAS_URI", key: uri}

    assert _scrub_backend_config(cfg) == {"uri_variable": "MONGODB_ATLAS_URI"}
    with pytest.raises(ProjectArtifactError, match="unsupported or unsafe"):
        _validated_backend_config("mongodb", cfg, resource_kind="Knowledge Base", strict=True)


def test_a_mongodb_kb_with_no_config_packages_as_remote():
    # A KB that relies on the default MONGODB_ATLAS_URI variable has an empty config.
    assert _validated_backend_config("mongodb", {}, resource_kind="Knowledge Base") == ("mongodb", {})


@pytest.mark.parametrize("backend", ["sqlite", "chroma"])
def test_local_backend_cannot_be_packaged_for_remote_deployment(backend):
    with pytest.raises(ProjectArtifactError, match=r"cannot be provisioned|retired Chroma"):
        _validated_backend_config(backend, {}, resource_kind="Knowledge Base")


def test_unknown_backend_cannot_be_packaged_as_remote():
    with pytest.raises(ProjectArtifactError, match="unknown vector-store backend"):
        _validated_backend_config("unknown", {}, resource_kind="Knowledge Base")


def test_strict_backend_config_refuses_values_ordinary_scrubbing_would_drop():
    with pytest.raises(ProjectArtifactError, match="unsupported or unsafe backend configuration"):
        _validated_backend_config(
            "postgres",
            {"host": "db.example", "password": _RAW_SECRET},
            resource_kind="Knowledge Base",
            strict=True,
        )


# --- reference collection -----------------------------------------------------


def test_collect_dependency_refs_reads_kb_mb_and_inline_kb():
    payload = {
        "data": {
            "nodes": [
                {"data": {"node": {"template": {"knowledge_base": {"value": "testKb"}}}}},
                {"data": {"node": {"template": {"memory_base": {"value": "testMb"}}}}},
                {"data": {"node": {"template": {"new_kb_name": {"value": "inlineKb"}}}}},
                {"data": {"node": {"template": {"unrelated": {"value": "ignore-me"}}}}},
            ]
        }
    }
    mb_names, kb_names = _collect_dependency_refs(payload)
    assert mb_names == {"testMb"}
    assert kb_names == {"testKb", "inlineKb"}


def _kb_node(node_id: str, kb: str) -> dict:
    return {"id": node_id, "data": {"node": {"template": {"knowledge_base": {"value": kb}}}}}


def _plain(node_id: str) -> dict:
    return {"id": node_id, "data": {"node": {"template": {}}}}


def _edge(source: str, target: str) -> dict:
    return {"source": source, "target": target}


def test_packaging_keeps_dependencies_of_nodes_selectable_in_a_partial_run():
    """A v2 partial run can start at the disconnected Knowledge node."""
    payload = {
        "data": {
            "nodes": [
                _plain("ChatInput-a"),
                _kb_node("Knowledge-wired", "policies"),
                _plain("ChatOutput-b"),
                _kb_node("Knowledge-stray", "ghost_gone"),
            ],
            "edges": [_edge("ChatInput-a", "Knowledge-wired"), _edge("Knowledge-wired", "ChatOutput-b")],
        }
    }
    _mb, kb_names = _collect_dependency_refs(payload)
    assert kb_names == {"policies", "ghost_gone"}


@pytest.mark.parametrize(
    ("nodes", "edges"),
    [
        # No Chat Input: every node without inputs is in the first layer, so the stray one runs.
        ([_plain("TextInput-a"), _plain("TextOutput-b"), _kb_node("Knowledge-stray", "ghost_gone")],
         [_edge("TextInput-a", "TextOutput-b")]),
        # A lone node is the whole run.
        ([_kb_node("Knowledge-only", "ghost_gone")], []),
        # A Chat Input fed by another node is not moved to its own first layer, so the stray one runs.
        ([_plain("Prompt-p"), _plain("ChatInput-a"), _plain("ChatOutput-b"), _kb_node("Knowledge-stray", "ghost_gone")],
         [_edge("Prompt-p", "ChatInput-a"), _edge("ChatInput-a", "ChatOutput-b")]),
        # One Chat Input fed by another node keeps the graph's layers even beside a free one, so it runs.
        ([_plain("ChatInput-a"), _plain("Prompt-p"), _plain("ChatInput-b"), _kb_node("Knowledge-stray", "ghost_gone")],
         [_edge("Prompt-p", "ChatInput-b")]),
    ],
)  # fmt: skip
def test_a_stray_knowledge_node_that_a_run_does_build_stays_a_dependency(nodes, edges):
    _mb, kb_names = _collect_dependency_refs({"data": {"nodes": nodes, "edges": edges}})
    assert kb_names == {"ghost_gone"}


def test_collect_dependency_refs_tolerates_malformed_payload():
    assert _collect_dependency_refs({}) == (set(), set())
    assert _collect_dependency_refs({"data": {"nodes": [None, {}, {"data": None}]}}) == (set(), set())


# --- full resolution (shape + backing-KB dedup + secret strip) ----------------


@pytest.mark.asyncio
async def test_resolve_dependencies_shapes_specs_and_strips_secret():
    owner_id = uuid4()
    flow_id = uuid4()

    mb = SimpleNamespace(
        id=uuid4(),
        user_id=owner_id,
        name="testMb",
        kb_name="testmb_backing",
        flow_id=flow_id,
        embedding_model="nomic-embed-text",
        threshold=1,
        auto_capture=True,
        preprocessing=False,
        preproc_model=None,
        preproc_instructions=None,
        preproc_kill_phrase=None,
    )
    backing_kb = SimpleNamespace(
        id=uuid4(),
        user_id=owner_id,
        name="testmb_backing",
        backend_type="postgres",
        backend_config={},
    )
    kb = SimpleNamespace(
        id=uuid4(),
        user_id=owner_id,
        name="testKb",
        backend_type="opensearch",
        # a raw api_key inlined next to the legitimate variable-name pointer
        backend_config={"index_name": "docs", "api_key_variable": _KEY_VAR_NAME, "api_key": _RAW_SECRET},
        model_selection={"provider": "Ollama", "name": "nomic-embed-text"},
        column_config=[{"column_name": "text", "vectorize": True, "identifier": True}],
    )

    session = AsyncMock()
    # exec order in _resolve_dependencies: MemoryBase -> backing KB -> KB
    session.exec.side_effect = [_exec_result([mb]), _exec_result([backing_kb]), _exec_result([kb])]

    snapshot = SimpleNamespace(
        owner_id=owner_id,
        payload={
            "data": {
                "nodes": [
                    {"data": {"node": {"template": {"knowledge_base": {"value": "testKb"}}}}},
                    {"data": {"node": {"template": {"memory_base": {"value": "testMb"}}}}},
                ]
            }
        },
    )

    user = SimpleNamespace(id=owner_id)
    with patch(
        "langflow.services.deployment_artifacts.builder.ensure_knowledge_base_permission",
        new_callable=AsyncMock,
    ) as authorize:
        deps = await _resolve_dependencies(
            session,
            user=user,
            owner_id=owner_id,
            workspace_id=uuid4(),
            project_id=uuid4(),
            snapshots=(snapshot,),
        )

    # MB is shaped and its backend is read from the backing KB
    assert [m["name"] for m in deps["memoryBases"]] == ["testMb"]
    assert deps["memoryBases"][0]["backendType"] == "postgres"
    assert deps["memoryBases"][0]["flowId"] == str(flow_id)
    # backing KB is NOT emitted as its own KB
    assert [k["name"] for k in deps["knowledgeBases"]] == ["testKb"]

    kb_item = deps["knowledgeBases"][0]
    assert kb_item["backendType"] == "opensearch"
    assert kb_item["embeddingProvider"] == "Ollama"
    # C1: raw secret stripped; routing + variable-name pointer preserved
    assert kb_item["backendConfig"] == {"index_name": "docs", "api_key_variable": _KEY_VAR_NAME}
    assert _RAW_SECRET not in json.dumps(deps)
    assert authorize.await_count == 2
    authorized_ids = {call.kwargs["kb_id"] for call in authorize.await_args_list}
    assert authorized_ids == {mb.id, kb.id}


@pytest.mark.asyncio
async def test_resolve_dependencies_reads_typed_column_config_flags():
    """KB rows can hold flags typed into the column table as strings; ``bool("false")`` is True."""
    owner_id = uuid4()
    kb = SimpleNamespace(
        id=uuid4(),
        user_id=owner_id,
        name="typedKb",
        backend_type="opensearch",
        backend_config={"index_name": "docs", "api_key_variable": _KEY_VAR_NAME},
        model_selection={"provider": "Ollama", "name": "nomic-embed-text"},
        column_config=[
            {"column_name": "question", "vectorize": True, "identifier": "true"},
            {"column_name": "answer", "vectorize": "true", "identifier": "false"},
            {"column_name": "category", "vectorize": "False", "identifier": ""},
        ],
    )
    session = AsyncMock()
    session.exec.side_effect = [_exec_result([kb])]
    snapshot = SimpleNamespace(
        owner_id=owner_id,
        payload={"data": {"nodes": [{"data": {"node": {"template": {"knowledge_base": {"value": "typedKb"}}}}}]}},
    )

    with patch(
        "langflow.services.deployment_artifacts.builder.ensure_knowledge_base_permission",
        new_callable=AsyncMock,
    ):
        deps = await _resolve_dependencies(
            session,
            user=SimpleNamespace(id=owner_id),
            owner_id=owner_id,
            workspace_id=uuid4(),
            project_id=uuid4(),
            snapshots=(snapshot,),
        )

    assert deps["knowledgeBases"][0]["columnConfig"] == [
        {"columnName": "question", "vectorize": True, "identifier": True},
        {"columnName": "answer", "vectorize": True, "identifier": False},
        {"columnName": "category", "vectorize": False, "identifier": False},
    ]


@pytest.mark.asyncio
async def test_resolve_dependencies_empty_when_no_refs_and_hits_no_db():
    session = AsyncMock()
    snapshot = SimpleNamespace(payload={"data": {"nodes": []}})
    owner_id = uuid4()
    deps = await _resolve_dependencies(
        session,
        user=SimpleNamespace(id=owner_id),
        owner_id=owner_id,
        workspace_id=uuid4(),
        project_id=uuid4(),
        snapshots=(snapshot,),
    )
    assert deps == {}
    session.exec.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("dependency_type", ["knowledge_base", "memory_base"])
async def test_resolve_dependencies_fails_when_a_reference_is_missing(dependency_type):
    owner_id = uuid4()
    field_name = "knowledge_base" if dependency_type == "knowledge_base" else "memory_base"
    snapshot = SimpleNamespace(
        owner_id=owner_id,
        payload={
            "data": {
                "nodes": [{"data": {"node": {"template": {field_name: {"value": "missing"}}}}}],
            }
        },
    )
    session = AsyncMock()
    session.exec.return_value = _exec_result([])

    with pytest.raises(ProjectArtifactError, match=r"referenced .* not found"):
        await _resolve_dependencies(
            session,
            user=SimpleNamespace(id=owner_id),
            owner_id=owner_id,
            workspace_id=uuid4(),
            project_id=uuid4(),
            snapshots=(snapshot,),
        )


@pytest.mark.asyncio
async def test_strict_resolve_dependencies_refuses_missing_reference_without_empty_fallback():
    owner_id = uuid4()
    snapshot = SimpleNamespace(
        owner_id=owner_id,
        payload={
            "data": {
                "nodes": [{"data": {"node": {"template": {"knowledge_base": {"value": "missing"}}}}}],
            }
        },
    )
    session = AsyncMock()
    session.exec.return_value = _exec_result([])

    with pytest.raises(ProjectArtifactError, match="referenced Knowledge Base"):
        await _resolve_dependencies(
            session,
            user=SimpleNamespace(id=owner_id),
            owner_id=owner_id,
            workspace_id=uuid4(),
            project_id=uuid4(),
            snapshots=(snapshot,),
            strict=True,
        )


@pytest.mark.asyncio
async def test_resolve_dependencies_fails_when_memory_base_backing_kb_is_missing():
    owner_id = uuid4()
    mb = SimpleNamespace(
        id=uuid4(),
        user_id=owner_id,
        name="testMb",
        kb_name="missing_backing",
    )
    session = AsyncMock()
    session.exec.side_effect = [_exec_result([mb]), _exec_result([])]
    snapshot = SimpleNamespace(
        owner_id=owner_id,
        payload={
            "data": {
                "nodes": [{"data": {"node": {"template": {"memory_base": {"value": "testMb"}}}}}],
            }
        },
    )

    with pytest.raises(ProjectArtifactError, match="backing Knowledge Base was not found"):
        await _resolve_dependencies(
            session,
            user=SimpleNamespace(id=owner_id),
            owner_id=owner_id,
            workspace_id=uuid4(),
            project_id=uuid4(),
            snapshots=(snapshot,),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("dependency_type", ["knowledge_base", "memory_base"])
async def test_resolve_dependencies_rejects_local_chroma(dependency_type):
    owner_id = uuid4()
    kb = SimpleNamespace(
        id=uuid4(),
        user_id=owner_id,
        name="localKb" if dependency_type == "knowledge_base" else "memory_backing",
        backend_type="chroma",
        backend_config={},
        model_selection={"provider": "OpenAI", "name": "text-embedding-3-small"},
        column_config=[],
    )
    if dependency_type == "knowledge_base":
        rows = [_exec_result([kb])]
        field_name = "knowledge_base"
        reference_name = "localKb"
    else:
        mb = SimpleNamespace(
            id=uuid4(),
            user_id=owner_id,
            name="testMb",
            kb_name="memory_backing",
            flow_id=uuid4(),
            embedding_model="text-embedding-3-small",
            threshold=1,
            auto_capture=True,
            preprocessing=False,
            preproc_model=None,
            preproc_instructions=None,
            preproc_kill_phrase=None,
        )
        rows = [_exec_result([mb]), _exec_result([kb])]
        field_name = "memory_base"
        reference_name = "testMb"
    session = AsyncMock()
    session.exec.side_effect = rows
    snapshot = SimpleNamespace(
        owner_id=owner_id,
        payload={
            "data": {
                "nodes": [{"data": {"node": {"template": {field_name: {"value": reference_name}}}}}],
            }
        },
    )

    with (
        patch(
            "langflow.services.deployment_artifacts.builder.ensure_knowledge_base_permission",
            new_callable=AsyncMock,
        ),
        pytest.raises(ProjectArtifactError, match="retired Chroma"),
    ):
        await _resolve_dependencies(
            session,
            user=SimpleNamespace(id=owner_id),
            owner_id=owner_id,
            workspace_id=uuid4(),
            project_id=uuid4(),
            snapshots=(snapshot,),
        )


@pytest.mark.asyncio
async def test_resolve_dependencies_rejects_conflicting_same_name_across_flow_owners():
    first_owner = uuid4()
    second_owner = uuid4()
    rows = [
        SimpleNamespace(
            id=uuid4(),
            user_id=first_owner,
            name="sharedName",
            backend_type="postgres",
            backend_config={},
            model_selection={"provider": "OpenAI", "name": "model-a"},
            column_config=[],
        ),
        SimpleNamespace(
            id=uuid4(),
            user_id=second_owner,
            name="sharedName",
            backend_type="postgres",
            backend_config={},
            model_selection={"provider": "OpenAI", "name": "model-b"},
            column_config=[],
        ),
    ]
    session = AsyncMock()
    session.exec.return_value = _exec_result(rows)
    snapshots = tuple(
        SimpleNamespace(
            owner_id=owner_id,
            payload={
                "data": {
                    "nodes": [{"data": {"node": {"template": {"knowledge_base": {"value": "sharedName"}}}}}],
                }
            },
        )
        for owner_id in (first_owner, second_owner)
    )

    with (
        patch(
            "langflow.services.deployment_artifacts.builder.ensure_knowledge_base_permission",
            new_callable=AsyncMock,
        ),
        pytest.raises(ProjectArtifactError, match="ambiguous across flow owners"),
    ):
        await _resolve_dependencies(
            session,
            user=SimpleNamespace(id=first_owner),
            owner_id=first_owner,
            workspace_id=uuid4(),
            project_id=uuid4(),
            snapshots=snapshots,
        )


@pytest.mark.asyncio
async def test_resolve_dependencies_ignores_unreferenced_cross_product_rows():
    first_owner = uuid4()
    second_owner = uuid4()

    def kb(owner_id, name, model):
        return SimpleNamespace(
            id=uuid4(),
            user_id=owner_id,
            name=name,
            backend_type="postgres",
            backend_config={},
            model_selection={"provider": "OpenAI", "name": model},
            column_config=[],
        )

    session = AsyncMock()
    session.exec.return_value = _exec_result(
        [
            kb(first_owner, "firstKb", "model-a"),
            kb(second_owner, "secondKb", "model-b"),
            # Matches the query's owner/name sets but was not referenced by
            # this owner's flow and must not be packaged.
            kb(first_owner, "secondKb", "wrong-model"),
        ]
    )
    snapshots = (
        SimpleNamespace(
            owner_id=first_owner,
            payload={"data": {"nodes": [{"data": {"node": {"template": {"knowledge_base": {"value": "firstKb"}}}}}]}},
        ),
        SimpleNamespace(
            owner_id=second_owner,
            payload={"data": {"nodes": [{"data": {"node": {"template": {"knowledge_base": {"value": "secondKb"}}}}}]}},
        ),
    )

    with patch(
        "langflow.services.deployment_artifacts.builder.ensure_knowledge_base_permission",
        new_callable=AsyncMock,
    ) as authorize:
        dependencies = await _resolve_dependencies(
            session,
            user=SimpleNamespace(id=first_owner),
            owner_id=first_owner,
            workspace_id=uuid4(),
            project_id=uuid4(),
            snapshots=snapshots,
        )

    assert [item["name"] for item in dependencies["knowledgeBases"]] == ["firstKb", "secondKb"]
    assert authorize.await_count == 2


def test_build_archive_emits_dependencies_in_a_v3_manifest():
    project_id = uuid4()
    snapshot = _FlowSnapshot(
        flow_id=uuid4(),
        name="Flow",
        payload={"data": {"nodes": [], "edges": []}},
    )
    dependencies = {"knowledgeBases": [{"name": "testKb", "backendType": "postgres"}]}

    artifact = _build_archive(
        project_id=project_id,
        project_name="Project",
        snapshots=(snapshot,),
        limits=ProjectArtifactLimits(),
        dependencies=dependencies,
    )

    with zipfile.ZipFile(io.BytesIO(artifact.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["schema_version"] == 3
    assert manifest["dependencies"] == dependencies
    assert artifact.dependencies == dependencies


@pytest.mark.parametrize("mode", ["local", "cloud"])
def test_retired_chroma_is_rejected_in_every_mode(mode):
    with pytest.raises(ProjectArtifactError, match="retired Chroma"):
        _validated_backend_config("chroma", {"mode": mode}, resource_kind="Knowledge Base")
