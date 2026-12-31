# Component run inspector

Unpublished notes for inspecting what a component received and returned in a
selected run, from the flow builder canvas.

The feature lands in steps:

1. A shared structured value tree. Trigger payloads and run records render
   through the same component. This step is described below.
2. Recording metadata on native trace spans and a read API that returns one
   component's inputs and outputs for one run, with redaction and truncation
   annotations.
3. A **Run data** tab in the canvas inspection panel, with run selection.
4. Links from the trigger events drawer and end-to-end tests.

Steps 1 and 2 are described below.

## Structured value tree

`StructuredValueTree` in
`src/frontend/src/components/core/structuredValueTree/` renders any JSON-like
value as a read-only, expandable tree. It replaces the private tree that used to
live in the trigger events drawer. `TriggerPayloadTree` is now a thin wrapper
that keeps its root label (**Payload**) and its `trigger-event-payload` test ID.

### Presentation

Each row shows the field name, a type tag (Object, Array, Text, Number,
Boolean, Null, or Unknown), and either the value or a field and item count.
Collections use native `<details>` disclosure, so they work with the keyboard
and screen readers without extra code. Children render only when their parent
is expanded, and a collection shows 50 children at a time with a **Show N
more** button. Very large or deeply nested values stay cheap to render.

Text renders through `JSON.stringify`, so `""` stays visibly different from a
missing field. Field names and values always render as text, never as markup.

Empty text, an empty array, and an empty object get an **Empty** tag beside the
literal (`""`, `[]`, `{}`). `null`, `false`, and `0` show only their literal,
because they are values rather than the absence of one. Trigger payloads get
the same tag.

### Paths

Every row has a path: a list of segments where object keys are strings and
array indexes are numbers. The root has the empty path. Keeping the segment type
means a key named `"0"` and the first item of an array stay distinct.

`formatValuePath(path)` formats a path for display, such as
`data.items[0].id`. Keys that are not plain identifiers use quoted brackets,
such as `headers["x-request-id"]`, so each formatted path points to exactly one
location. Each row carries its formatted path in a `data-value-path` attribute.
`valuePathKey`, `isSameValuePath`, and `isValuePathAncestor` compare paths.

### Annotations

A caller passes `annotations`: a list of `{ path, kind, original_length? }`
entries that sit beside the value rather than inside it. A payload that happens
to contain a marker-like key or a string such as `"[REDACTED]"` is never
mistaken for an annotation. Without annotations, every value renders as given,
which is how the trigger drawer shows the already redacted payload from the
events API.

| Kind | What the tree shows |
| --- | --- |
| `redacted` | A **Redacted** tag and no value. A redacted collection cannot be expanded. |
| `truncated` | The shortened value with a **Truncated** tag. With `original_length`, the tag reads "Truncated from N characters" for text or "Truncated from N items" for arrays. |
| `unserializable` | A **Not serializable** tag. A stand-in value, such as a text description, is shown when the recorder left one; `null` is hidden. |

The field names match the run record API, so its responses pass straight
through.

### Selection

With `onSelectPath`, every row gets a **Select** button whose accessible name
includes the formatted path, such as "Select data.items[0].id". The button sits
outside the `<summary>`, so selecting a collection does not expand or collapse
it. The callback receives the path, the value at that path, and the annotations
at that path.

`selectedPath` marks one row as selected (`aria-pressed` on its button and a
highlighted row). When the tree mounts, the ancestors of the selected path start
expanded and enough children are shown to reveal it, so a picker reopened on a
saved path shows that path. Siblings stay collapsed unless
`defaultExpandDepth` opens their level.

`defaultExpandDepth` sets how many levels start expanded. The default of 1
opens only the root.

### Strings

Labels live under `structuredValue.*` in all nine locale catalogs. The former
`triggers.events.payloadTree.*` keys moved there with their existing
translations.

### Tests

- `src/frontend/src/components/core/structuredValueTree/__tests__/`: the cases
  that used to cover the trigger payload tree, plus paths, annotations, the
  **Empty** tag, selection by mouse and keyboard, and an axe pass.
- `src/frontend/src/components/core/triggers/eventsDrawer/__tests__/TriggerPayloadTree.test.tsx`
  runs unchanged against the wrapper.

## Run records

The backend reads run records from the native tracer's spans. Nothing new is
stored: the tracer already writes one span per component build, with the
component's inputs and outputs, under a trace whose ID is the run ID. This step
records which component each span belongs to, tells the canvas the run ID, and
adds a read API.

### Span attributes

`NativeTracer` adds these attributes to every component span. Spans without a
vertex, such as human-in-the-loop event spans and LangChain child spans, get
none of them.

| Attribute | Value |
| --- | --- |
| `langflow.component.id` | The vertex ID, such as `ChatInput-ab12c`. |
| `langflow.component.execution` | 1 for the first build in the run, then 2, 3, and so on for repeated builds in a loop or cycle. |
| `langflow.component.output_names` | The keys of the outputs the component returned. Written only when the build ends. |

`end_trace` merges the component's outputs, its error, and its logs into one
stored object. `output_names` is how the reader separates them, so an output
named `error` or `logs` stays an output. On a component span, the tracer never
writes over such an output. The error is left out of the object, because the
span's `error` column already holds it. The logs go under
`langflow.component.logs` instead of `logs`. Spans without component identity
merge as before. A build that never ended, which the tracer writes at teardown,
keeps its identity but has no `output_names`.

Spans written before these attributes existed still resolve. The tracer derives
each component span's ID from the run ID and `vertex_id` for the first build,
or `vertex_id#n` for build n, so the reader computes the same IDs. Display
names are never used to match a component.

### Run ID on the build stream

The `vertices_sorted` event now carries `run_id`, the ID the trace is stored
under. Before this, the canvas knew only the build's queue job ID.

A foreground canvas build used to start its tracers under one random ID while
graph construction ran, then move the graph to a second random ID. Vertex
builds used the second ID and the trace used the first. The build now passes
its run ID into graph construction, so the trace, the vertex builds, and
`vertices_sorted` share one ID. Builds that already passed a job ID or run ID
are unchanged.

### Configuration

`GET /api/v1/config` returns `native_tracing_enabled` to signed-in callers. It
is `true` only when tracing is on (`LANGFLOW_DEACTIVATE_TRACING` is not set)
and native tracing is on (`LANGFLOW_NATIVE_TRACING`, default `true`). The
canvas can hide the run inspector when it is `false`, because no records are
written.

### API

Both routes live in `src/backend/base/langflow/api/v1/run_inspection.py`. The
query and masking logic lives in
`src/backend/base/langflow/services/tracing/inspection.py`.

`GET /api/v1/monitor/runs?flow_id=…&limit=…&before=…&before_run_id=…` lists
a flow's recorded runs, newest first, without payloads. `limit` defaults to 20
and is at most 100. Runs are ordered by start time, then by run ID. The
response is `{ runs, next_before, next_before_run_id }`. Pass `next_before` as
`before` and `next_before_run_id` as `before_run_id` to read the next page;
both are `null` on the last page. The run ID keeps runs that started at the
same moment from being skipped at a page boundary. `before` alone leaves out
every run that started at exactly that time, and `before_run_id` without
`before` answers 422. Each run has `run_id`,
`status`, `started_at`, `ended_at`, `latency_ms`, `session_id`,
`component_ids`, and `trigger_event_id`. `component_ids` lists the components
with a span in the run. `trigger_event_id` is set when a trigger event started
the run.

`GET /api/v1/monitor/runs/{run_id}/components/{component_id}?flow_id=…&execution=…`
returns one component's record in one run. `execution` is optional. Without
it, the response holds every build of the component. With it, the response
holds only that build, counting from 1, and only that build's payloads are
loaded. A component in a loop over many rows can have thousands of builds, so a
client that shows one build at a time should pass `execution`.

| Field | Meaning |
| --- | --- |
| `state` | `recorded`, `not_executed` (the run exists but the component has no span in it), or `run_not_found` (no trace yet). |
| `resolved_by` | `attribute` or `derived_span_id`, for a recorded component. |
| `run` | The run's status and times, or `null` for `run_not_found`. |
| `execution_count` | How many builds the component has in the run, whether or not `execution` was passed. `0` unless `state` is `recorded`. |
| `executions` | One entry per build, ordered by execution number, or only the build `execution` names. Empty when no build has that number. |

Each execution has `execution`, `status`, `started_at`, `ended_at`,
`latency_ms`, `error`, `inputs`, `outputs`, `outputs_recorded`, and `logs`.
`error`, `inputs`, `outputs`, and `logs` are each `{ value, annotations }`, the
shape the structured value tree takes. `error.value` is the error text, or
`null` when the build did not fail. `outputs_recorded` is `false` when the run
ended before the build reported a result, so an empty result and a missing one
look different.

The trace is written when the run ends, so a client can retry `run_not_found`
for a short time after a run finishes.

### Masking and truncation

The reader walks each recorded value and returns a copy. The stored record is
never changed. The error text is walked too, because exception text can quote
request URLs or the values a validator rejected.

- A value under a credential-like key, using the same key rules as
  transactions, becomes `null` with a `redacted` annotation. This covers spans
  recorded before component-level masking.
- A string equal to a mask that an earlier layer wrote (`**********`, `*****`,
  `***REDACTED***`, or `[REDACTED]`) becomes `null` with a `redacted`
  annotation, so mask text is never shown as data. A mask inside a longer
  string stays as text.
- Text longer than `max_text_length` and arrays longer than `max_items_length`
  are cut, with a `truncated` annotation that carries the original length.
  These are the server settings `/config` already reports as
  `serialization_max_text_length` and `serialization_max_items_length`.
- Values nested more than 32 levels deep become `null` with an
  `unserializable` annotation.
- Empty values pass through unchanged.

### Authorization

Both routes need read access to the flow, the same as the other monitor routes.
The flow is loaded share-aware, then checked with
`ensure_flow_permission(FlowAction.READ)`. A flow the caller cannot read, an
unknown flow, and a plugin denial all answer 404, never 403. A run is read only
through the flow that recorded it; a run of another flow answers 404. The
routes are registered in `scripts/ci/authz_endpoint_matrix.json`.

Only the flow's owner gets a component's error text. Any other reader, such as
a collaborator an authorization plugin grants `read`, gets
`Workflow execution failed.` as `error.value` for a failed build. This is the
message build streams already send to callers who do not own the flow. Inputs,
outputs, and logs are the same for every reader.

### Tests

- `src/backend/tests/unit/services/tracing/test_native_tracer.py`: the span
  attributes, execution numbers, `output_names`, and spans without a vertex.
- `src/backend/tests/unit/services/tracing/test_inspection.py`: the value
  walker, output separation, and span matching.
- `src/backend/tests/unit/api/v1/test_run_inspection_api.py`: both routes
  against rows written by the real tracer and legacy rows, including
  authorization, paging, and trigger links.
- `src/backend/tests/unit/api/test_build_run_id_event.py`: a real canvas build
  whose `vertices_sorted` run ID reads back through the API.
- `src/backend/tests/unit/api/v1/test_endpoints.py`: the
  `native_tracing_enabled` config flag.
