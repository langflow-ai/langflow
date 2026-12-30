# Component execution spans

Langflow's OTLP export emits one `component.execute` span for each component a
run executes, under that run's `flow.execute` span. The spans split a run's
latency by component, which `flow.execute` alone can't do.

On by default. Set `LANGFLOW_OTEL_COMPONENT_SPANS=false` to turn them off.

## Why

The question came from load testing (Jira LE-2714): as concurrency grows, which
stage gets slower, such as chat input, the model call, a tool call, or chat
output? The OTLP export answered "the run got slower" but not where.

The native tracer already records component-level traces, but it writes them to
Langflow's own database. Under load, that database is usually the constraint
being measured, so the instrument changes what it measures. These spans go out
over OTLP to a collector instead, and nothing is written to the database.

The first OTLP export (langflow-ai/langflow#14213) left out per-component spans
because they could carry component payloads. These carry identifiers only, so
that concern doesn't apply. The export boundary is unchanged: the spans are
emitted under the existing `langflow.observability` tracer, which the span
filter already allows.

## What a span carries

| Attribute | Value |
|---|---|
| `component.type` | The component's catalog type key, such as `ChatInput`, `Agent`, or `Prompt Template`, rather than the Python class name or dispatch type. Unambiguous catalog aliases resolve to their canonical key (for example, `Prompt` reports `Prompt Template`), and any type outside the catalog is recorded as `unknown`. Bounded by the catalog plus `unknown`, so it suits a metric dimension, for example in the collector's spanmetrics connector. |
| `component.id` | The vertex id, such as `ChatInput-a1B2c`. Unique per flow. Use it for trace search, not as a metric dimension. |
| `status` | `ok`, `error`, `paused`, or `cancelled`, the same values as `flow.execute`. |
| `error.type` | The root exception type, only when the component fails. |

The span never carries inputs, outputs, the display name (users can edit it), or
exception messages. Span status and `error.type` are set by Langflow, not the
SDK, because the SDK's exception recording writes the message onto a span event.

## Where the span starts and ends

The span wraps `Vertex._build_results`, which is the component's own work. It
excludes:

- Upstream vertex builds triggered from `_build_each_vertex_in_params_dict`.
- The `build_start` event and the transaction log write in `Vertex.build`.
- Frozen or inactive vertices, which do no work and get no span.

The span is made current, so spans opened inside the component nest under it.
That includes MCP tool calls, database queries, and nested flow runs.

## Parenting

The graph keeps its open flow span in `Graph._flow_span`, set and restored by
`flow_execution_span`. A component span parents to that span explicitly rather
than to the current context. `async_start` opens its flow span inside an async
generator, where it can't be made current, so a component span that used the
current context would land beside the flow span or in another trace.

A flow run from inside a component, such as a flow used as a tool, opens its own
flow span on its own graph, so its components land under it.

`_flow_span` is not part of the graph's saved state. `__setstate__` defaults it
to `None`.

## Subgraphs

Components inside a subgraph, such as **Loop** iterations, get no span. This
matches `flow.execute`, which also skips subgraphs, so a loop over N items
doesn't multiply the span count by N. The **Loop** component's own span covers
the whole loop.

## Volume

One span per top-level component per run. A typical chat flow adds three to ten
spans per run, against roughly 50 database spans per run measured under load.

## Tests

`src/lfx/tests/unit/graph/test_component_execution_span.py` runs real graphs in a
subprocess and exports through `ApplicationOnlySpanProcessor`. It checks
parenting on both the current-span and async-generator paths, nesting of work
inside a component, identifier-only attributes, catalog-bounded `component.type`
normalization and unknown-type mapping, error reporting without the message,
the toggle, and the subgraph rule.
`test_flow_span_events_boundary.py` now expects one component span per
component, and its prompt and exception-message sweeps cover those spans.
