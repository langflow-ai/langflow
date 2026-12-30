"""Regression tests ensuring anonymous public visitors cannot share a FileSystem sandbox."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest
from lfx.components.files_and_knowledge.filesystem import FileSystemToolComponent, _pinned_user_id_var
from lfx.graph.graph.base import Graph
from lfx.services.authorization import PUBLIC_ANONYMOUS_ACTOR_ID
from lfx.services.authorization.base import ExecutionPrincipal

if TYPE_CHECKING:
    from pathlib import Path


def _build_component(
    *,
    monkeypatch: pytest.MonkeyPatch,
    base_dir: Path,
    auto_login: bool,
    force_isolation: bool = False,
    user_id: object | None = None,
    graph: Graph | None = None,
) -> FileSystemToolComponent:
    monkeypatch.setenv("LANGFLOW_FS_TOOL_BASE_DIR", str(base_dir))
    component = FileSystemToolComponent(root_path="", read_only=False)
    component._resolve_auto_login = lambda: auto_login  # type: ignore[method-assign]
    if force_isolation:
        component._force_isolation = True
    if graph is not None:
        graph.add_component(component)
    if user_id is not None:
        component._user_id = user_id  # type: ignore[assignment]
    return component


def _anonymous_case(case: str) -> tuple[object | None, Graph | None]:
    if case == "component_uuid":
        return PUBLIC_ANONYMOUS_ACTOR_ID, None
    if case == "component_str":
        return str(PUBLIC_ANONYMOUS_ACTOR_ID), None
    if case == "component_str_upper":
        return f"  {str(PUBLIC_ANONYMOUS_ACTOR_ID).upper()}  ", None
    if case == "graph_uuid":
        return None, Graph(user_id=str(PUBLIC_ANONYMOUS_ACTOR_ID))
    if case == "graph_raw_uuid":
        graph = Graph()
        graph.user_id = PUBLIC_ANONYMOUS_ACTOR_ID  # type: ignore[assignment]
        return None, graph
    if case == "principal_only":
        graph = Graph(user_id="flow-owner")
        graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="public_link",
        )
        return "flow-owner", graph
    if case == "principal_with_end_user":
        graph = Graph(user_id="flow-owner")
        graph.end_user_id = "service-end-user"
        graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="public_link",
        )
        return "flow-owner", graph
    if case == "component_anon_with_owner_graph":
        return PUBLIC_ANONYMOUS_ACTOR_ID, Graph(user_id="flow-owner")
    if case == "end_user_anon_with_service_user":
        graph = Graph(user_id="service-account")
        graph.end_user_id = str(PUBLIC_ANONYMOUS_ACTOR_ID)
        return "service-account", graph
    if case == "spoofed_headless_anon":
        graph = Graph(user_id=str(PUBLIC_ANONYMOUS_ACTOR_ID))
        graph._headless_filesystem_user_id = str(PUBLIC_ANONYMOUS_ACTOR_ID)
        graph.execution_principal = ExecutionPrincipal(
            kind="headless_operator",
            family="lfx_headless",
        )
        return None, graph
    if case == "legacy_public_chat_with_owner":
        graph = Graph(user_id="flow-owner")
        graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="legacy_public_chat",
        )
        return "flow-owner", graph
    if case == "a2a_public":
        graph = Graph(user_id=str(PUBLIC_ANONYMOUS_ACTOR_ID))
        graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="a2a",
        )
        return PUBLIC_ANONYMOUS_ACTOR_ID, graph
    if case == "a2a_public_with_end_user":
        graph = Graph(user_id=str(PUBLIC_ANONYMOUS_ACTOR_ID))
        graph.end_user_id = "service-end-user"
        graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="a2a",
        )
        return None, graph
    if case == "a2a_public_component_anon_with_owner_graph":
        graph = Graph(user_id="flow-owner")
        graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="a2a",
        )
        return PUBLIC_ANONYMOUS_ACTOR_ID, graph
    msg = f"Unexpected case: {case}"
    raise AssertionError(msg)


class TestAnonymousPublicPrincipalRefused:
    @pytest.mark.parametrize(
        "case",
        [
            "component_uuid",
            "component_str",
            "component_str_upper",
            "graph_uuid",
            "graph_raw_uuid",
            "principal_only",
            "principal_with_end_user",
            "component_anon_with_owner_graph",
            "end_user_anon_with_service_user",
            "spoofed_headless_anon",
            "legacy_public_chat_with_owner",
            "a2a_public",
            "a2a_public_with_end_user",
            "a2a_public_component_anon_with_owner_graph",
        ],
    )
    @pytest.mark.parametrize("mode", ["auto_login_false", "force_isolation"])
    def test_validate_root_raises_permission_error_without_creating_user_dir(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        case: str,
        mode: str,
    ) -> None:
        base = tmp_path / "base"
        user_id, graph = _anonymous_case(case)
        component = _build_component(
            monkeypatch=monkeypatch,
            base_dir=base,
            auto_login=mode == "force_isolation",
            force_isolation=mode == "force_isolation",
            user_id=user_id,
            graph=graph,
        )

        with pytest.raises(PermissionError, match="requires an authenticated user"):
            component._validate_root()

        assert component._resolve_user_id() is None
        assert not (base / "users").exists()
        assert not (base / "shared").exists()

    def test_pinned_public_anonymous_user_id_resolves_to_none(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = tmp_path / "base"
        component = _build_component(
            monkeypatch=monkeypatch,
            base_dir=base,
            auto_login=False,
            user_id="user-alice",
        )
        token = _pinned_user_id_var.set(str(PUBLIC_ANONYMOUS_ACTOR_ID))
        try:
            assert component._resolve_user_id() is None
            with pytest.raises(PermissionError, match="requires an authenticated user"):
                component._validate_root()
        finally:
            _pinned_user_id_var.reset(token)

        assert not (base / "users").exists()

    def test_tool_calls_fail_closed_for_anonymous_public_visitors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = tmp_path / "base"
        visitor_a_graph = Graph(user_id=str(PUBLIC_ANONYMOUS_ACTOR_ID))
        visitor_a_graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="public_link",
        )
        visitor_b_graph = Graph(user_id=str(PUBLIC_ANONYMOUS_ACTOR_ID))
        visitor_b_graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="public_link",
        )

        visitor_a = _build_component(
            monkeypatch=monkeypatch,
            base_dir=base,
            auto_login=False,
            user_id=PUBLIC_ANONYMOUS_ACTOR_ID,
            graph=visitor_a_graph,
        )
        visitor_b = _build_component(
            monkeypatch=monkeypatch,
            base_dir=base,
            auto_login=False,
            user_id=PUBLIC_ANONYMOUS_ACTOR_ID,
            graph=visitor_b_graph,
        )

        tools_a = {tool.name: tool for tool in asyncio.run(visitor_a._get_tools())}
        tools_b = {tool.name: tool for tool in asyncio.run(visitor_b._get_tools())}

        write_res = json.loads(tools_a["write_file"].func("secret.txt", "visitor-a-data"))
        read_res = json.loads(tools_b["read_file"].func("secret.txt"))
        glob_res = json.loads(tools_b["glob_search"].func("**/*"))

        assert "error" in write_res
        assert "requires an authenticated user" in write_res["error"]
        assert "error" in read_res
        assert "requires an authenticated user" in read_res["error"]
        assert "error" in glob_res
        assert "requires an authenticated user" in glob_res["error"]
        assert not (base / "users").exists()
        assert not (base / "shared").exists()

    def test_build_metadata_reports_refused_for_anonymous_public_principal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = tmp_path / "base"
        graph = Graph(user_id=str(PUBLIC_ANONYMOUS_ACTOR_ID))
        graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="public_link",
        )
        component = _build_component(
            monkeypatch=monkeypatch,
            base_dir=base,
            auto_login=False,
            user_id=PUBLIC_ANONYMOUS_ACTOR_ID,
            graph=graph,
        )

        metadata = component.build_metadata().data
        assert metadata["mode"] == "refused"
        assert metadata["effective_root"] is None
        assert "requires an authenticated user" in metadata["resolution_error"]
        assert not (base / "users").exists()


class TestAuthenticatedAndAutoLoginUnchanged:
    def test_authenticated_a2a_preserves_isolated_owner_workspace(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = tmp_path / "base"
        owner_graph = Graph(user_id="a2a-owner")
        owner_graph.execution_principal = ExecutionPrincipal(
            kind="anonymous_public",
            actor_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
            family="a2a",
            interactive=False,
            allow_explicit_shares=False,
        )
        owner = _build_component(
            monkeypatch=monkeypatch,
            base_dir=base,
            auto_login=False,
            user_id="a2a-owner",
            graph=owner_graph,
        )
        other = _build_component(monkeypatch=monkeypatch, base_dir=base, auto_login=False, user_id="other-user")

        assert owner.build_metadata().data["mode"] == "isolated"
        assert owner._write_file("a2a.txt", "owner-only")["status"] == "created"
        assert "owner-only" in owner._read_file("a2a.txt")["content"]
        assert "error" in other._read_file("a2a.txt")
        assert len(list((base / "users").iterdir())) == 2

    def test_two_authenticated_users_remain_isolated(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        base = tmp_path / "base"
        alice = _build_component(monkeypatch=monkeypatch, base_dir=base, auto_login=False, user_id="user-alice")
        bob = _build_component(monkeypatch=monkeypatch, base_dir=base, auto_login=False, user_id="user-bob")

        assert alice._write_file("secret.txt", "alice-only")["status"] == "created"
        assert "error" in bob._read_file("secret.txt")
        assert "alice-only" in alice._read_file("secret.txt")["content"]
        assert len(list((base / "users").iterdir())) == 2

    def test_auto_login_true_single_user_mode_uses_shared_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = tmp_path / "base"
        component = _build_component(monkeypatch=monkeypatch, base_dir=base, auto_login=True, user_id=None)

        assert component._write_file("notes.txt", "shared-ok")["status"] == "created"
        assert (base / "shared" / "notes.txt").read_text(encoding="utf-8") == "shared-ok"
        assert component.build_metadata().data["mode"] == "shared"
