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

All four steps are described below.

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

## Run data tab

The canvas inspection panel has two tabs: **Parameters**, which holds the
existing field settings, and **Run data**, which shows what the selected
component received and returned in one run. The panel header title and
subtitle follow the active tab. The active tab is kept when the builder selects
another component.

The code lives in
`src/frontend/src/pages/FlowPage/components/InspectionPanel/components/RunData/`.

### Canvases that cannot be edited

When the canvas is locked, read-only for the current user, or being changed by
an agent, the panel shows only **Run data** and hides **Parameters**. Before
this step the panel did not render on those canvases at all.

A locked or read-only canvas lets the builder click a component to select it,
so a viewer of a shared flow can open its run data. Selection is the only thing
that changes there. `getCanvasSelection` in
`src/frontend/src/pages/FlowPage/components/PageComponent/utils/` sets it up:

- React Flow's `elementsSelectable` is on, but dragging, connecting, focusing,
  deleting, and the selection menu stay off, as before.
- Shift-drag box selection is off (`selectionKeyCode` is `null`), and edges
  cannot be selected (`defaultEdgeOptions` sets `selectable: false`).
- The canvas gets the `canvas-inspect-only` class. Its rules in
  `src/frontend/src/style/classes.css` keep the inside of each node from taking
  pointer events, so a click selects the node and its fields cannot be edited.
  Notes take no pointer events at all. Before this step, React Flow set
  `pointer-events: none` on every node box of such a canvas, because nodes
  were neither selectable nor draggable.
- The node toolbar and the update shortcut stay off on a locked flow, as they
  already were for a user with read-only access.

Selection stays off while an agent or the assistant is changing the flow, and
while a saved version is shown. The run shortcut (`P`), the output shortcut
(`O`), and copy act on a selected component on these canvases, as they do
elsewhere. None of them changes the flow, and the run shortcut still needs
execute permission.

The panel opens on such a canvas when the builder's stored panel preference is
on, or from a `?run=` link. The panel's toggle lives in the node toolbar, which
these canvases do not show.

### Run selection

The inspector shows either **Latest run** or one pinned run.

- **Latest run** follows the run the canvas started most recently. Before the
  canvas starts a run, it shows the newest recorded run of the flow.
- A pinned run stays selected until the builder picks **Latest run** or clears
  the pin. Starting a new canvas run does not move it.
- Selecting another component keeps the run. Picking another run keeps the
  component.
- Switching to another flow clears the selection.

A pinned run lives in the `?run=<run ID>` query parameter, so a reload or a
shared link shows the same run. A value that is not a UUID is dropped from the
URL. Opening a link with `?run=` selects the **Run data** tab and shows the
inspection panel for that page session, without changing the stored panel
preference.

While a run is pinned, a chip at the top of the canvas reads "Inspecting run
from 10:42 AM" with a **Clear** button, so the pin stays visible after the
panel closes. When the run is not in the loaded run list, the chip shows the
first eight characters of the run ID instead.

State lives in `src/frontend/src/stores/runInspectionStore.ts`. URL sync and
the end-of-build signal live in
`src/frontend/src/pages/FlowPage/hooks/use-run-inspection-sync.ts`.

### Live run ID

The canvas learns the run ID from the build stream:

- AG-UI runs, which is how the canvas runs a flow, report it in
  `RUN_STARTED`. Background runs, such as flows that can pause for human
  input, are recorded under their job ID.
- The older build stream reports it as `run_id` on `vertices_sorted`.

Runs from the shareable playground are recorded for the visitor, so the canvas
inspector ignores them.

### Run selector

The selector lists **Latest run** and the flow's recent runs, newest first.
Each run shows its start time, a status icon, its duration, and a lightning
icon when a trigger started it. Times show the clock time for runs from today
and the date as well for older runs, in the interface language. **Show older
runs** loads the next page with the run list cursor. The list refreshes each
time the selector opens.

### Builds

A component that ran more than once in the run, such as one inside a loop,
shows "Execution 2 of 5" with previous and next buttons. The inspector loads one
build at a time with the `execution` query parameter. If the shown build number
does not exist in the selected run, the inspector moves to the last build.

### Sections

Each build shows these sections, rendered with `StructuredValueTree` so masked
and shortened values carry the same tags as everywhere else:

- **Error**, only when the build failed, with a **Redacted** or **Truncated**
  tag when the API annotated the text. A masked error has no text, so the
  section shows only the **Redacted** tag.
- **Inputs**, followed by a collapsed "Not recorded in this run" list of node
  fields that have no recorded value. `code` and `_type` are left out.
- **Outputs**, one tree per output, labeled with the output's display name,
  followed by a collapsed "Not produced in this run" list of declared outputs
  that the build did not return.
- **Logs**, collapsed, only when there are any.

A top-level input or output field whose text holds a JSON object or array is
shown as a tree. A note says so, and **Show raw text** switches back to the
recorded text. A field with an annotation keeps its recorded text, because
shortened text is not valid JSON.

The server checks whole strings against the mask list but does not look
inside JSON text. When the browser parses a field, it applies the same mask
list to the strings inside it, so a trigger adapter's `[REDACTED]` in an
`event_payload` shows as a **Redacted** tag rather than as data. The browser
does not apply the credential key rules inside parsed text, because the raw
text, which is already visible, holds the same values.

The expand button opens the same sections in a wide dialog with two levels
expanded.

### States

| Situation | What the tab shows |
| --- | --- |
| Value recorded and non-empty | The tree. |
| Value recorded and empty | The tree with an **Empty** tag, or the literal for `null`, `false`, and `0`. |
| Node field missing from the record | Listed under "Not recorded in this run". |
| Declared output missing from the record | Listed under "Not produced in this run". |
| `outputs_recorded` is `false` | "The run ended before this component reported a result." |
| `state` is `not_executed` | "Did not run in this run", with likely causes: a branch skipped it, its frozen result was reused, or it was outside a partial run. |
| Not executed and the flow was saved after the run started | The same, plus "This component may be newer than the run." |
| The canvas run is still building | "Run in progress". The record is not requested yet. |
| `run_not_found` within 10 seconds of the canvas build ending | "Run in progress", while the inspector polls with a back-off from 0.5 to 2 seconds. |
| `run_not_found` after that | "Run data is not available yet", with **Try again**. |
| The record request answers 404 | "This run does not belong to this flow, or you cannot view it." |
| `native_tracing_enabled` is `false` | "Run recording is turned off on this server." No requests are sent. |
| The flow has no recorded runs | "No runs yet. Run the flow to see what this component received and returned." |

The "may be newer" check compares the flow's `updated_at` with the run's start
time, because the API does not report when a component was added.

`native_tracing_enabled` comes from `/api/v1/config` and is stored in the
utility store. It counts as on until the config loads, so the tab does not
flash the "turned off" message on page load.

### Requests

The hooks live in `src/frontend/src/controllers/API/queries/run-inspection/`:

- `useGetFlowRunsQuery` pages through `GET /api/v1/monitor/runs` with
  `before` and `before_run_id`.
- `useGetComponentRunRecordQuery` reads
  `GET /api/v1/monitor/runs/{run_id}/components/{component_id}` for one build.

`useInfiniteRequest` in the request processor now takes the page parameter type
as a generic, so the run list cursor stays typed.

### Strings

Labels live under `inspectionPanel.tabs.*` and `inspectionPanel.runData.*` in
all nine locale catalogs. A loop build is "Execution" in English. Languages that
use one word for both a run and an execution use a separate word for a build,
such as "Durchlauf" in German and "Pasada" in Spanish.

### Tests

- `src/frontend/src/pages/FlowPage/components/InspectionPanel/__tests__/RunDataTab.test.tsx`:
  one case per row of the states table, plus switching components and runs,
  the build selector, JSON text, the expand dialog, and older runs.
- `src/frontend/src/pages/FlowPage/components/InspectionPanel/__tests__/InspectionPanel.test.tsx`:
  the tabs and the read-only mode.
- `src/frontend/src/pages/FlowPage/components/PageComponent/__tests__/read-only-canvas-selection.test.tsx`
  and `PageComponent/utils/__tests__/get-canvas-selection.test.ts`: selecting a
  component on a read-only canvas with React Flow, and the selection settings
  for each canvas state. The `canvas-inspect-only` CSS rules need a browser and
  are not covered by Jest.
- `src/frontend/src/CustomNodes/GenericNode/__tests__/restore-dismissed-node.test.tsx`:
  no node toolbar or update shortcut on a locked flow.
- `src/frontend/src/pages/FlowPage/components/InspectionPanel/__tests__/PinnedRunChip.test.tsx`
  and `InspectionPanelHeader.test.tsx`.
- `src/frontend/src/pages/FlowPage/components/InspectionPanel/components/RunData/__tests__/run-data-utils.test.ts`:
  the poll interval, field lists, annotation paths, and JSON parsing.
- `src/frontend/src/stores/__tests__/runInspectionStore.test.ts` and
  `src/frontend/src/pages/FlowPage/hooks/__tests__/use-run-inspection-sync.test.tsx`:
  latest and pinned selection, resets, the live run, and `?run=` links.
- `src/frontend/src/controllers/API/queries/run-inspection/__tests__/run-inspection-queries.test.tsx`:
  request parameters and run list paging.
- `src/frontend/src/utils/__tests__/buildUtils-run-id.test.ts` and
  `src/frontend/src/controllers/API/agui/__tests__/consume-background-events.test.ts`:
  the live run ID from both build streams.

## Inspect on canvas

The trigger events drawer offers **Inspect on canvas** next to **Open flow** for
each event. It opens the trigger's flow with the event's run pinned, so the
builder can select a component and read what it received and returned in that
run. The button shows only when `ENABLE_INSPECTION_PANEL` is on.

A trigger run is recorded under the event's job ID, so the link uses
`job_id` as the run ID. The button stays focusable but inert, with the same
reason as **Open flow**, when the event has not started a run yet. It also
waits while the event's run is in progress (`claimed` or `dispatched`) and
says so, because the run's record is written only when the run ends. Until
then the **Run data** tab would report the run as finished but not saved. The
drawer polls its events, so the button turns on when the run ends. The reason
comes from `inspectRunBlockedKeyOf`.

The link closes the drawer, then navigates:

- From another page, such as **Settings** > **Triggers**, or from another
  flow, it opens `/flow/<flow ID>?run=<job ID>`.
- From the trigger's own canvas, it changes only the query string. The folder
  route and any other query parameters stay, and the canvas does not reload.
- From the trigger's own canvas with that run already pinned, it does not
  navigate. The address would not change, so the `?run=` sync would not react,
  and the flow page's leave guard would treat the navigation as leaving. The
  button calls `showRunDataPanel` instead, the helper the sync also uses.

Either way the `?run=` link pins the run, selects the **Run data** tab, and
shows the inspection panel, as described in
[Run selection](#run-selection). The trigger node is not selected for the
builder, because the run can involve any component in the flow.

The hook lives in
`src/frontend/src/components/core/triggers/hooks/use-inspect-run-on-canvas.ts`,
and the URL helpers live in `src/frontend/src/pages/FlowPage/run-link.ts`.

### Leaving the flow

The flow page blocks navigation while the flow has unsaved changes or is
building. A blocked navigation asks to save or, during a build, stops the
build. Pinning or clearing a run changes only `?run=`, so the page lets it
through: picking a run in the selector, clearing the pin, and the canvas link
above neither ask to save nor stop a running build. `changesOnlyPinnedRun`
decides this. A change to the path, the hash, or any other query parameter is
still blocked. The guard is `useFlowLeaveBlocker` in
`src/frontend/src/pages/FlowPage/hooks/use-flow-leave-blocker.ts`, which the
flow page calls, and its tests render that hook.

### Escape in Run data overlays

The canvas unselects every component when the builder presses Escape, and an
unselected component closes the inspection panel. Without a guard, pressing
Escape to close the run selector or the wide Run data dialog also closed the
panel, and focus fell to the page body. Both overlays stop the Escape event
after Radix handles it, so the overlay closes, the panel stays, and focus
returns to the control that opened it. The guard is `keepSelectionOnEscape`
in the `RunData` folder.

### Strings

`triggers.events.inspectRun` and `triggers.events.inspectRunHint` are in all
nine locale catalogs. Korean and Turkish keep "Component" in English, as the
rest of their catalogs do.

### End-to-end tests

The Playwright stack starts the backend with `LANGFLOW_DEACTIVATE_TRACING`
set, so it records no runs. The specs fake the two run inspection routes and
turn `native_tracing_enabled` on in `/api/v1/config` with
`installRunInspectionMocks` in `src/frontend/tests/utils/run-inspection-mocks.ts`.
Records are keyed by run ID and component type, because canvas component IDs
end in a random suffix. The backend tests cover the real routes.

- `src/frontend/tests/core/features/run-data-inspector.spec.ts`:
  - On a flow with Chat Input and Chat Output, the **Run data** tab shows the
    latest run. Picking an older run pins it, another component keeps it, a
    reload keeps it, and **Clear** returns to the latest run.
  - **Inspect on canvas** pins a trigger event's run from the trigger's canvas
    without leaving the page, and from **Settings** > **Triggers** by opening
    the flow.
- `src/frontend/tests/a11y/run-data.a11y.spec.ts`: IBM accessibility scans of
  the **Run data** tab, the run menu, and the wide dialog, plus keyboard use of
  the run selector and focus return when the dialog closes. The run menu scan
  has a baseline, `tests/a11y/baselines/chromium__canvas-run-data-run-menu__1.json`,
  for the known Radix portal finding (`aria_content_in_landmark`) that the
  other dropdown menu scans also record.

### Unit tests

- `src/frontend/src/pages/FlowPage/__tests__/run-link.test.tsx`: the URL
  helpers, and a data router with the flow page's blocker that lets a pinned
  run through and still blocks leaving.
- `src/frontend/src/components/core/triggers/__tests__/use-inspect-run-on-canvas.test.tsx`:
  the link from Settings, from the same flow, and from another flow.
- `src/frontend/src/components/core/triggers/__tests__/TriggerEventsDrawer.test.tsx`:
  the button, the navigation from Settings and from the canvas, and the inert
  state when the event has no run.
- `src/frontend/src/pages/FlowPage/components/InspectionPanel/__tests__/RunDataTab.test.tsx`:
  Escape closes the dialog and the run menu without reaching the canvas.
