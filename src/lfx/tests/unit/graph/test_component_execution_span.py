"""One application span per component execution, so latency can be split by component.

``flow.execute`` says a run was slow but not where. Under load the question is which stage grows:
chat input, the model call, a tool call, chat output. The native tracer answers it, but it writes
its spans to Langflow's own database, which is the resource a load test is usually measuring, so
the instrument perturbs what it measures. A ``component.execute`` span per component answers it
from the OTLP export instead, with nothing written to the database.

The span carries identifiers only (the component's type and id), for the same reason the flow
span does: component inputs and outputs are flow content and must never reach the operator's APM.

The end-to-end cases run in a subprocess because the tracer provider is process-global. They export
through ``ApplicationOnlySpanProcessor``, the real filter, so a span the filter would drop fails here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

pytest.importorskip("opentelemetry.sdk.trace.export.in_memory_span_exporter")

from lfx.observability import COMPONENT_SPANS_ENV, component_spans_enabled

PROBE = """
import asyncio, json, sys

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import Decision, ParentBased, Sampler, SamplingResult

from lfx.observability import APPLICATION_TRACER_NAME, ApplicationOnlySpanProcessor

MODE = sys.argv[1]


class DropFlowRoots(Sampler):
    # Stands in for a trace id ratio sampler that happened to drop this run's trace. Any other
    # root is kept, so a component span that started a trace of its own would be exported.
    def should_sample(self, parent_context, trace_id, name, kind=None, attributes=None, links=None, trace_state=None):
        if name == "flow.execute":
            return SamplingResult(Decision.DROP)
        return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)

    def get_description(self):
        return "DropFlowRoots"


exporter = InMemorySpanExporter()
provider = TracerProvider(sampler=ParentBased(root=DropFlowRoots())) if MODE == "flow_sampled_out" else TracerProvider()
provider.add_span_processor(ApplicationOnlySpanProcessor(exporter))
trace.set_tracer_provider(provider)

from lfx.components.input_output import ChatInput, ChatOutput
from lfx.custom import Component
from lfx.graph import Graph
from lfx.io import MessageInput, Output
from lfx.schema.message import Message


class Middle(Component):
    display_name = "Middle"
    name = "Middle"
    inputs = [MessageInput(name="input_value", display_name="Input")]
    outputs = [Output(name="message", display_name="Message", method="respond")]

    def respond(self) -> Message:
        # Stands in for anything a component does that opens its own span: an MCP tool call,
        # a database query, a nested flow. What matters is what it parents to.
        with trace.get_tracer(APPLICATION_TRACER_NAME).start_as_current_span("probe.inner"):
            pass
        if MODE == "failing":
            raise TypeError("payload that must not be exported")
        return Message(text=f"echo {self.input_value.text}")


class CustomInline(Component):
    display_name = "CustomInline"
    name = "CustomInline"
    inputs = [MessageInput(name="input_value", display_name="Input")]
    outputs = [Output(name="message", display_name="Message", method="echo")]

    def echo(self) -> Message:
        return Message(text=f"custom {self.input_value.text}")


def build():
    chat_input = ChatInput(_id="chat-input")
    chat_input.set(input_value="secret prompt text")
    middle = Middle(_id="middle")
    middle.set(input_value=chat_input.message_response)
    if MODE == "seed_bundle_component":
        custom = CustomInline(_id="custom-inline")
        custom.set(input_value=middle.respond)
        chat_output = ChatOutput(_id="chat-output")
        chat_output.set(input_value=custom.echo)
        graph = Graph(chat_input, chat_output, flow_id="11111111-1111-1111-1111-111111111111")
        graph.get_vertex("middle").data["type"] = "ext:acme:AcmeModelComponent@official"
        return graph
    chat_output = ChatOutput(_id="chat-output")
    chat_output.set(input_value=middle.respond)
    return Graph(chat_input, chat_output, flow_id="11111111-1111-1111-1111-111111111111")


async def main():
    graph = build()
    raised = None
    try:
        if MODE in ("caller_opens", "failing", "turned_off", "seed_bundle_component"):
            with graph.flow_execution_span():
                async for _ in graph.async_start(open_flow_span=False):
                    pass
        elif MODE in ("async_start_opens", "flow_sampled_out"):
            # The flow span is opened inside the generator and cannot be made current, so a
            # component span that only looked at the current context would miss it.
            async for _ in graph.async_start():
                pass
        elif MODE == "subgraph":
            graph._is_subgraph = True
            async for _ in graph.async_start():
                pass
    except Exception as exc:  # noqa: BLE001 - the probe reports it rather than failing
        raised = type(exc).__name__

    provider.force_flush()
    spans = [
        {
            "name": s.name,
            "span_id": s.context.span_id,
            "trace_id": s.context.trace_id,
            "parent": s.parent.span_id if s.parent else None,
            "attributes": dict(s.attributes or {}),
            "status_code": s.status.status_code.name,
            "status_description": s.status.description,
            "events": [e.name for e in s.events],
        }
        for s in exporter.get_finished_spans()
    ]
    print("PROBE_RESULT " + json.dumps({"spans": spans, "raised": raised}))


asyncio.run(main())
"""


def run_probe(mode: str, *, component_spans: str | None = None, extra_env: dict[str, str] | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env.pop(COMPONENT_SPANS_ENV, None)
    if component_spans is not None:
        env[COMPONENT_SPANS_ENV] = component_spans
    if extra_env:
        env.update(extra_env)
    with tempfile.TemporaryDirectory() as tmp:
        probe_path = Path(tmp) / "probe.py"
        probe_path.write_text(PROBE, encoding="utf-8")
        completed = subprocess.run(  # noqa: S603
            [sys.executable, str(probe_path), mode],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    assert completed.returncode == 0, completed.stderr
    lines = [ln for ln in completed.stdout.splitlines() if ln.startswith("PROBE_RESULT ")]
    assert lines, f"probe printed no result.\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    return json.loads(lines[0].removeprefix("PROBE_RESULT "))


def _named(result: dict, name: str) -> list[dict]:
    return [s for s in result["spans"] if s["name"] == name]


def _by_component_id(result: dict) -> dict[str, dict]:
    return {s["attributes"]["component.id"]: s for s in _named(result, "component.execute")}


def test_each_component_gets_one_span_under_the_flow_span():
    result = run_probe("caller_opens")

    assert result["raised"] is None
    flow_spans = _named(result, "flow.execute")
    assert len(flow_spans) == 1, result["spans"]
    components = _by_component_id(result)
    assert set(components) == {"chat-input", "middle", "chat-output"}, result["spans"]
    for span in components.values():
        assert span["parent"] == flow_spans[0]["span_id"]
        assert span["trace_id"] == flow_spans[0]["trace_id"]
        assert span["attributes"]["status"] == "ok"
        assert span["status_code"] == "UNSET"
    assert components["chat-input"]["attributes"]["component.type"] == "ChatInput"
    assert components["chat-output"]["attributes"]["component.type"] == "ChatOutput"
    # Middle is an inline custom Component not in the catalog, so it is mapped to unknown.
    assert components["middle"]["attributes"]["component.type"] == "unknown"


def test_component_spans_carry_identifiers_only():
    """The boundary the flow span keeps. Inputs and outputs are flow content."""
    result = run_probe("caller_opens")

    spans = _named(result, "component.execute")
    assert len(spans) == 3, result["spans"]
    for span in spans:
        assert set(span["attributes"]) == {"component.type", "component.id", "status"}, span
        assert "secret prompt text" not in json.dumps(span)


def test_work_inside_a_component_nests_under_its_span():
    """A tool call or a query made by a component is attributed to that component in a trace."""
    result = run_probe("caller_opens")

    (inner,) = _named(result, "probe.inner")
    assert inner["parent"] == _by_component_id(result)["middle"]["span_id"]


def test_component_spans_find_a_flow_span_that_is_not_current():
    """``async_start`` opens the flow span inside a generator, where it cannot be made current.

    The component spans still have to land under it, or a run driven that way shows its
    components as siblings of the flow span, or as separate traces.
    """
    result = run_probe("async_start_opens")

    flow_spans = _named(result, "flow.execute")
    assert len(flow_spans) == 1, result["spans"]
    components = _by_component_id(result)
    assert set(components) == {"chat-input", "middle", "chat-output"}, result["spans"]
    for span in components.values():
        assert span["parent"] == flow_spans[0]["span_id"]


def test_a_sampled_out_flow_keeps_its_components_out_too():
    """A dropped flow span still parents its components, so they follow its sampling decision.

    The flow span is not current on the ``async_start`` path. If a component span skipped a
    flow span because it was not recording, it would start a trace of its own and be sampled
    on its own, so the APM would show component spans with no flow above them.
    """
    result = run_probe("flow_sampled_out")

    assert result["raised"] is None
    assert result["spans"] == []


def test_a_failing_component_reports_its_error_type_only():
    result = run_probe("failing")

    assert result["raised"] is not None
    middle = _by_component_id(result)["middle"]
    assert middle["attributes"]["status"] == "error"
    assert middle["attributes"]["error.type"] == "TypeError"
    assert middle["status_code"] == "ERROR"
    assert middle["status_description"] == "TypeError"
    # The SDK's own exception recording writes the message onto an event; it must stay off.
    assert middle["events"] == []
    assert "payload that must not be exported" not in json.dumps(result["spans"])


def _bare_vertex(**attrs):
    from lfx.graph.vertex.base import Vertex

    vertex = Vertex.__new__(Vertex)
    for name, value in attrs.items():
        setattr(vertex, name, value)
    return vertex


def test_the_type_is_the_catalog_type_not_the_dispatch_type():
    """A component with a Tool output dispatches as the generic ``Component``.

    Labeling the span with that would put every tool component in one spanmetrics group.
    """
    vertex = _bare_vertex(id="Calculator-1", data={"type": "CalculatorComponent"}, vertex_type="Component")

    assert vertex._component_span_attributes() == {
        "component.type": "CalculatorComponent",
        "component.id": "Calculator-1",
    }


def test_the_dispatch_type_is_the_fallback():
    vertex = _bare_vertex(id="node-1", data={}, vertex_type="ChatInput")

    assert vertex._component_span_attributes() == {"component.type": "ChatInput", "component.id": "node-1"}


def test_a_partly_built_vertex_still_gets_attributes_it_has():
    """The span must not turn a build into an AttributeError of its own."""
    assert _bare_vertex(id="node-1")._component_span_attributes() == {"component.id": "node-1"}
    assert _bare_vertex()._component_span_attributes() == {}


def test_unrecognized_component_types_map_to_unknown():
    """Arbitrary data.type values or unknown fallbacks must not become metric dimensions."""
    from lfx.graph.vertex.base import UNKNOWN_COMPONENT_TYPE

    sentinel = "leakcanary-TYPE-7731-user@example.com"
    assert _bare_vertex(
        id="custom-1", data={"type": sentinel}, vertex_type="Component"
    )._component_span_attributes() == {
        "component.type": UNKNOWN_COMPONENT_TYPE,
        "component.id": "custom-1",
    }
    assert _bare_vertex(
        id="custom-2", data={}, vertex_type="MyPrivateCustomComponent"
    )._component_span_attributes() == {
        "component.type": UNKNOWN_COMPONENT_TYPE,
        "component.id": "custom-2",
    }


@pytest.mark.parametrize(
    ("raw_type", "expected"),
    [
        ("Prompt", "Prompt Template"),
        ("Prompt Template", "Prompt Template"),
        ("PromptComponent", "Prompt Template"),
        ("AgentComponent", "Agent"),
        ("MCP", "MCPTools"),
    ],
)
def test_unambiguous_catalog_aliases_resolve_to_canonical_key(raw_type, expected):
    """Legacy and class-name aliases fold into one canonical catalog key."""
    vertex = _bare_vertex(id="node-1", data={"type": raw_type}, vertex_type="Component")

    assert vertex._component_span_attributes() == {
        "component.type": expected,
        "component.id": "node-1",
    }


def test_runtime_catalog_index_covers_extensions_and_ambiguous_aliases(monkeypatch):
    """Canonical extension keys pass through, unique aliases normalize, and ambiguous aliases stay bounded."""
    from types import MappingProxyType

    from lfx.graph.vertex.base import UNKNOWN_COMPONENT_TYPE, _resolve_catalog_component_type
    from lfx.utils.component_aliases import ComponentIdentityIndex

    fake_index = ComponentIdentityIndex(
        canonical_keys=frozenset(
            {
                "ext:example:CustomWidget@official",
                "ext:example:AlphaIssue@official",
                "ext:example:BetaIssue@official",
            }
        ),
        aliases=MappingProxyType(
            {
                "CustomWidget": frozenset({"ext:example:CustomWidget@official"}),
                "issue_create": frozenset(
                    {
                        "ext:example:AlphaIssue@official",
                        "ext:example:BetaIssue@official",
                    }
                ),
            }
        ),
    )
    monkeypatch.setattr("lfx.interface.components.get_component_identity_index", lambda: fake_index)

    assert _resolve_catalog_component_type("ext:example:CustomWidget@official") == "ext:example:CustomWidget@official"
    assert _resolve_catalog_component_type("CustomWidget") == "ext:example:CustomWidget@official"
    assert _resolve_catalog_component_type("issue_create") == "issue_create"
    assert _resolve_catalog_component_type("not-in-catalog") == UNKNOWN_COMPONENT_TYPE


def test_missing_catalog_index_fails_closed_to_unknown(monkeypatch):
    """Without any catalog index, even built-in names map to unknown instead of raising."""
    from lfx.graph.vertex.base import UNKNOWN_COMPONENT_TYPE, _resolve_catalog_component_type

    monkeypatch.setattr("lfx.interface.components.get_component_identity_index", lambda: None)
    monkeypatch.setattr("lfx.graph.vertex.base._bundled_component_identity_index", lambda: None)

    assert _resolve_catalog_component_type("ChatInput") == UNKNOWN_COMPONENT_TYPE


def _write_extension_manifest(root: Path, *, ext_id: str, bundle_name: str, rel_bundle_path: str) -> Path:
    bundle_dir = root / rel_bundle_path
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (root / "extension.json").write_text(
        json.dumps(
            {
                "id": ext_id,
                "version": "0.1.0",
                "name": ext_id,
                "description": f"Test bundle {bundle_name}",
                "lfx": {"compat": ["1"]},
                "bundles": [{"name": bundle_name, "path": rel_bundle_path}],
            }
        ),
        encoding="utf-8",
    )
    return bundle_dir


def test_installed_extension_discovery_covers_wheel_editable_bases_and_never_imports(tmp_path, monkeypatch):
    """Static discovery handles wheel and editable installs plus special bases without importing."""
    from importlib import metadata as importlib_metadata
    from pathlib import PurePosixPath

    from lfx.extension.catalog import discover_extension_catalog_entries
    from lfx.graph.vertex.base import (
        UNKNOWN_COMPONENT_TYPE,
        _cached_bundled_component_identity_index,
        _resolve_catalog_component_type,
    )
    from lfx.utils.component_aliases import build_component_identity_index

    class _FakeDist:
        def __init__(self, *, name, root, texts, files=(), entry_points=()):
            self.metadata = {"Name": name}
            self._root = root
            self._texts = texts
            self.files = [PurePosixPath(path) for path in files]
            self.entry_points = importlib_metadata.EntryPoints(entry_points)

        def read_text(self, filename):
            return self._texts.get(filename)

        def locate_file(self, path):
            return self._root / str(path)

    # Wheel-style distribution with extension.json listed in RECORD.
    wheel_root = tmp_path / "wheel_site"
    wheel_pkg = wheel_root / "lfx_alpha"
    alpha_bundle = _write_extension_manifest(
        wheel_pkg, ext_id="lfx-alpha", bundle_name="alpha", rel_bundle_path="components/alpha"
    )
    (alpha_bundle / "models.py").write_text(
        'raise AssertionError("must not import")\n'
        "class AlphaModelComponent(LCModelComponent):\n"
        '    name = "AlphaModel"\n'
        '    display_name = "Alpha Model"\n'
        "class AlphaEmbedComponent(LCEmbeddingsModel):\n"
        '    name = "AlphaEmbed"\n'
        "class AlphaCachedComponent(ComponentWithCache):\n"
        '    display_name = "Alpha Cached"\n'
        "class _Helper:\n"
        "    pass\n",
        encoding="utf-8",
    )
    (alpha_bundle / "bases.py").write_text(
        'raise AssertionError("must not import")\nclass AlphaBase(Component):\n    pass\n',
        encoding="utf-8",
    )
    (alpha_bundle / "derived.py").write_text(
        'raise AssertionError("must not import")\nclass AlphaChild(AlphaBase):\n    name = "AlphaChild"\n',
        encoding="utf-8",
    )
    wheel_dist = _FakeDist(
        name="lfx-alpha",
        root=wheel_root,
        texts={
            "RECORD": "lfx_alpha/extension.json,sha256=abc,123\n",
            "entry_points.txt": "",
            "direct_url.json": "",
        },
        files=("lfx_alpha/extension.json",),
    )

    # Editable-style distribution with pyproject.toml manifest found via langflow.extensions.
    editable_site = tmp_path / "editable_src"
    editable_pkg = editable_site / "lfx_beta"
    beta_bundle = editable_pkg / "components" / "beta"
    beta_bundle.mkdir(parents=True)
    (editable_pkg / "__init__.py").write_text('raise AssertionError("must not import")\n', encoding="utf-8")
    (editable_pkg / "pyproject.toml").write_text(
        "[tool.langflow.extension]\n"
        'id = "lfx-beta"\n'
        'version = "0.1.0"\n'
        'name = "Beta"\n'
        'description = "Editable test extension"\n'
        "\n"
        "[tool.langflow.extension.lfx]\n"
        'compat = ["1"]\n'
        "\n"
        "[[tool.langflow.extension.bundles]]\n"
        'name = "beta"\n'
        'path = "components/beta"\n',
        encoding="utf-8",
    )
    (beta_bundle / "beta_tool.py").write_text(
        'raise AssertionError("must not import")\n'
        "class BetaToolComponent(Component):\n"
        '    name = "BetaTool"\n'
        '    display_name = "Beta Tool"\n',
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(editable_site))
    editable_dist = _FakeDist(
        name="lfx-beta",
        root=tmp_path / "empty_dist",
        texts={
            "RECORD": "lfx_beta-0.1.0.dist-info/METADATA,sha256=abc,10\n",
            "entry_points.txt": "[langflow.extensions]\nbeta = lfx_beta\n",
            "direct_url.json": "",
        },
        entry_points=(importlib_metadata.EntryPoint(name="beta", value="lfx_beta", group="langflow.extensions"),),
    )

    entries = discover_extension_catalog_entries(
        distributions=[wheel_dist, editable_dist],
        default_seed_dir=None,
        lfx_bundles_entry_points=(),
        dev_state_dir=tmp_path / "no-dev",
        components_path=(),
    )
    index = build_component_identity_index(entries)
    assert index.canonical_keys == frozenset(
        {
            "ext:alpha:AlphaModelComponent@official",
            "ext:alpha:AlphaEmbedComponent@official",
            "ext:alpha:AlphaCachedComponent@official",
            "ext:alpha:AlphaBase@official",
            "ext:alpha:AlphaChild@official",
            "ext:beta:BetaToolComponent@official",
        }
    )
    assert index.aliases["AlphaModel"] == frozenset({"ext:alpha:AlphaModelComponent@official"})
    assert index.aliases["AlphaEmbed"] == frozenset({"ext:alpha:AlphaEmbedComponent@official"})
    assert index.aliases["Alpha Cached"] == frozenset({"ext:alpha:AlphaCachedComponent@official"})
    assert index.aliases["AlphaChild"] == frozenset({"ext:alpha:AlphaChild@official"})
    assert index.aliases["BetaTool"] == frozenset({"ext:beta:BetaToolComponent@official"})
    assert "lfx_alpha" not in sys.modules
    assert "lfx_beta" not in sys.modules

    monkeypatch.setattr("lfx.interface.components.get_component_identity_index", lambda: None)
    _cached_bundled_component_identity_index.cache_clear()
    try:
        assert _resolve_catalog_component_type("ext:fake:NotInstalledComponent@official") == UNKNOWN_COMPONENT_TYPE
    finally:
        _cached_bundled_component_identity_index.cache_clear()


def test_extension_catalog_discovery_all_sources_and_precedence(tmp_path, monkeypatch):
    """Precedence is installed > seed > lfx_bundles > dev > inline across all five sources."""
    from importlib import metadata as importlib_metadata
    from pathlib import PurePosixPath

    from lfx.extension.catalog import discover_extension_catalog_entries

    class _FakeDist:
        def __init__(self, *, name, root, rel_manifest):
            self.metadata = {"Name": name}
            self._root = root
            self.files = [PurePosixPath(rel_manifest)]
            self.entry_points = importlib_metadata.EntryPoints(())

        def read_text(self, filename):
            return f"{self.files[0]},sha256=abc,10\n" if filename == "RECORD" else ""

        def locate_file(self, path):
            return self._root / str(path)

    def _write_component(directory: Path, filename: str, class_name: str) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / filename).write_text(
            f'raise AssertionError("must not import")\nclass {class_name}(Component):\n    name = "{class_name}"\n',
            encoding="utf-8",
        )

    # 1. installed claims "shared"
    inst_root = tmp_path / "inst_site"
    inst_bundle = _write_extension_manifest(
        inst_root / "lfx_inst", ext_id="lfx-inst", bundle_name="shared", rel_bundle_path="components/shared"
    )
    _write_component(inst_bundle, "mod.py", "InstalledSharedComponent")
    inst_dist = _FakeDist(name="lfx-inst", root=inst_root, rel_manifest="lfx_inst/extension.json")

    # 2. seed tries to shadow "shared" and claims "seed_only"
    seed_dir = tmp_path / "seed"
    _write_component(
        _write_extension_manifest(
            seed_dir / "s_shared", ext_id="seed-shared", bundle_name="shared", rel_bundle_path="components/shared"
        ),
        "mod.py",
        "SeedSharedComponent",
    )
    _write_component(
        _write_extension_manifest(
            seed_dir / "s_only", ext_id="seed-only", bundle_name="seed_only", rel_bundle_path="components/seed_only"
        ),
        "mod.py",
        "SeedOnlyComponent",
    )

    # 3. lfx_bundles tries to shadow "seed_only" and claims "bundles_only"
    bundles_site = tmp_path / "bundles_site"
    bundles_pkg = bundles_site / "fake_lfx_bundles"
    bundles_pkg.mkdir(parents=True)
    (bundles_pkg / "__init__.py").write_text('raise AssertionError("must not import")\n', encoding="utf-8")
    _write_component(bundles_pkg / "seed_only", "mod.py", "BundlesSeedShadowComponent")
    _write_component(bundles_pkg / "bundles_only", "mod.py", "BundlesOnlyComponent")
    monkeypatch.syspath_prepend(str(bundles_site))
    bundles_ep = importlib_metadata.EntryPoint(name="fake_bundles", value="fake_lfx_bundles", group="lfx.bundles")

    # 4. dev tries to shadow "bundles_only" and claims "dev_only"
    dev_dir = tmp_path / "dev_state"
    dev_dir.mkdir(parents=True)
    dev_ext_1 = tmp_path / "dev_ext_1"
    dev_ext_2 = tmp_path / "dev_ext_2"
    _write_component(
        _write_extension_manifest(
            dev_ext_1, ext_id="dev-bundles", bundle_name="bundles_only", rel_bundle_path="components/bundles_only"
        ),
        "mod.py",
        "DevBundlesShadowComponent",
    )
    _write_component(
        _write_extension_manifest(
            dev_ext_2, ext_id="dev-only", bundle_name="dev_only", rel_bundle_path="components/dev_only"
        ),
        "mod.py",
        "DevOnlyComponent",
    )
    (dev_dir / "dev_extensions.json").write_text(
        json.dumps(
            {
                "version": 1,
                "extensions": [
                    {"path": str(dev_ext_1), "registered_at": "2026-12-23T00:00:00Z"},
                    {"path": str(dev_ext_2), "registered_at": "2026-12-23T00:00:00Z"},
                ],
            }
        ),
        encoding="utf-8",
    )

    # 5. inline tries to shadow "dev_only" and claims "inline_only" (@extra)
    inline_dir = tmp_path / "inline"
    _write_component(inline_dir / "dev_only", "mod.py", "InlineDevShadowComponent")
    _write_component(inline_dir / "inline_only", "mod.py", "InlineOnlyComponent")

    catalog = discover_extension_catalog_entries(
        distributions=[inst_dist],
        seed_dir_env=str(seed_dir),
        default_seed_dir=None,
        lfx_bundles_entry_points=(bundles_ep,),
        dev_state_dir=dev_dir,
        components_path=(inline_dir,),
    )
    assert list(catalog["shared"]) == ["ext:shared:InstalledSharedComponent@official"]
    assert list(catalog["seed_only"]) == ["ext:seed_only:SeedOnlyComponent@official"]
    assert list(catalog["bundles_only"]) == ["ext:bundles_only:BundlesOnlyComponent@official"]
    assert list(catalog["dev_only"]) == ["ext:dev_only:DevOnlyComponent@official"]
    assert list(catalog["inline_only"]) == ["ext:inline_only:InlineOnlyComponent@extra"]
    assert "fake_lfx_bundles" not in sys.modules


def test_seed_bundle_component_resolves_without_runtime_cache(tmp_path):
    """Standalone runs resolve discovered bundle keys on component.execute spans."""
    seed_dir = tmp_path / "seed"
    acme_bundle = _write_extension_manifest(
        seed_dir / "acme", ext_id="lfx-acme", bundle_name="acme", rel_bundle_path="components/acme"
    )
    (acme_bundle / "model.py").write_text(
        'raise AssertionError("must not import")\n'
        "class AcmeModelComponent(Component):\n"
        '    name = "AcmeModel"\n'
        '    display_name = "Acme Model"\n',
        encoding="utf-8",
    )

    result = run_probe("seed_bundle_component", extra_env={"LANGFLOW_SEED_DIR": str(seed_dir)})

    assert result["raised"] is None
    components = _by_component_id(result)
    assert components["middle"]["attributes"]["component.type"] == "ext:acme:AcmeModelComponent@official"
    assert components["custom-inline"]["attributes"]["component.type"] == "unknown"


def test_uninstalled_ext_key_maps_to_unknown(monkeypatch):
    from lfx.graph.vertex.base import (
        UNKNOWN_COMPONENT_TYPE,
        _cached_bundled_component_identity_index,
        _resolve_catalog_component_type,
    )

    monkeypatch.setattr("lfx.interface.components.get_component_identity_index", lambda: None)
    _cached_bundled_component_identity_index.cache_clear()
    try:
        assert _resolve_catalog_component_type("ext:fake:NotInstalledComponent@official") == UNKNOWN_COMPONENT_TYPE
    finally:
        _cached_bundled_component_identity_index.cache_clear()


@pytest.mark.parametrize("off", ["false", "0", "no", "off", " FALSE "])
def test_component_spans_can_be_turned_off(off):
    """Paired with the flow span, which must still export.

    Without it, an empty list reads the same whether the toggle worked or nothing exported.
    """
    result = run_probe("turned_off", component_spans=off)

    assert _named(result, "component.execute") == []
    assert len(_named(result, "flow.execute")) == 1


def test_subgraph_components_emit_no_spans():
    """Same rule as the flow span: a loop over N items must not multiply the span count by N.

    The Loop component's own span covers the whole loop.
    """
    result = run_probe("subgraph")

    assert _named(result, "component.execute") == []


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "", "maybe", "flase"])
def test_only_a_recognised_false_value_turns_them_off(value, monkeypatch):
    """A typo must not silently stop telemetry the operator believes is running."""
    monkeypatch.setenv(COMPONENT_SPANS_ENV, value)

    assert component_spans_enabled() is True


def test_component_spans_are_on_by_default(monkeypatch):
    monkeypatch.delenv(COMPONENT_SPANS_ENV, raising=False)

    assert component_spans_enabled() is True


def test_a_graph_restored_from_state_has_no_open_flow_span():
    """Cache and checkpoint payloads predate the attribute, and a span must never be restored."""
    from lfx.components.input_output import ChatInput, ChatOutput
    from lfx.graph import Graph

    chat_input = ChatInput(_id="chat-input")
    chat_output = ChatOutput(_id="chat-output")
    chat_output.set(input_value=chat_input.message_response)
    graph = Graph(chat_input, chat_output)

    assert "_flow_span" not in graph.__getstate__()

    restored = Graph.__new__(Graph)
    restored.__setstate__(graph.__getstate__())

    assert restored._flow_span is None
