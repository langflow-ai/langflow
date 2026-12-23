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

The field names match the planned run record API, so its responses can pass
straight through.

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
