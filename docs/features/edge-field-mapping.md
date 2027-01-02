# Edge field mapping

Unpublished notes on passing one field of a component's structured output into
another component's input, such as the sender number from a trigger event into
the **To** field of a messaging component.

The feature lands in steps:

1. The run-time contract in `lfx`: the stored format, edge validation, value
   resolution during a run, and `lfx validate` checks.
2. Canvas support for inputs that have a handle: a field picker on connect, a
   path chip, and an edge label. See
   [Mapping a field on the canvas](#mapping-a-field-on-the-canvas).
3. Canvas support for text, number, and true or false fields that have no
   handle. See
   [Mapping into a field without a handle](#mapping-into-a-field-without-a-handle).
4. More sample sources for the picker.

Steps 1 to 3 are described below.

## Stored format

A mapped connection is an ordinary edge with one more key in `edge.data`,
beside the handles:

```json
"data": {
  "sourceHandle": { "dataType": "InboundWebhookTrigger", "id": "trigger", "name": "trigger_event", "output_types": ["JSON"] },
  "targetHandle": { "fieldName": "input_value", "id": "output", "inputTypes": ["Message"], "type": "str" },
  "fieldMapping": { "version": 1, "path": ["payload", "data", "from"], "onMissing": "error" }
}
```

The handles keep their usual shape, so the edge ID and the React Flow handle IDs
don't change. An edge without `fieldMapping` passes the whole output, as before.

| Key | Meaning |
| --- | --- |
| `version` | Format version. This engine reads only `1`. A higher version stops the flow with a message that asks you to update Langflow. Defaults to `1`. |
| `path` | A list of segments. A string is an object key. A whole number is a list index, and a negative index counts from the end, so `-1` is the last item. 1 to 32 segments. |
| `onMissing` | `"error"` (default) stops the run when the field is missing. `"default"` uses the input's saved value instead and adds a notice to the component's log. `"default"` is refused when the saved value is a global variable. |

The path is never parsed from dotted text, so a key such as `"a.b"` or
`"first name"` is unambiguous, and the key `"0"` differs from the index `0`.
Messages show paths the way the canvas tree does, for example
`payload.items[0].id` or `headers["x-request-id"]`.

The flow stores only the path. It never stores a sample value. Every run reads
the field from that run's live upstream value.

## Which connections can carry a mapping

The source output must be structured: its types include `JSON`, `Data`,
`Table`, or `DataFrame`. A `Message` output has no fields to map.

The target field decides which kinds of value it accepts:

| Target field | Kinds |
| --- | --- |
| `type` is `str`, including `MessageTextInput`, `MultilineInput`, and `MessageInput` | Text |
| `type` is `int` | Whole number |
| `type` is `float` | Number |
| `type` is `bool` | True or false |
| Any other field whose `input_types` include `Data`, `JSON`, `DataFrame`, or `Table` | Each of JSON (`Data` or `JSON`), Table (`DataFrame` or `Table`), and Message (`Message`) that `input_types` names |

The scalar type wins, so a `str` field that also accepts `Data` receives text.
A field whose only structured type is `Message` can't receive a mapped value.

Many handles accept more than one kind. Parser takes JSON or a Table. Loop,
Chat Output, Type Convert, Save File, and Split Text also take a Message. For
these fields, the shape of each run's value picks the kind, as described in
[Converting the value](#converting-the-value).

A connection can't carry a mapping into:

- A secret (`password`) field.
- A list field.
- An advanced field.
- A tool-mode field on a component in tool mode, because an agent fills it.
- A field that takes tools.
- A dropdown (`options`).
- A field of type `auth`, `code`, `connect`, `connection_ref`, `file`, `mcp`,
  `model`, `mustache`, `prompt`, or `tools`, or any other field that matches no
  kind above.

The engine also refuses a mapping on:

- An edge in the legacy `baseClasses` handle format.
- A source that isn't a `Component`. Only component vertices resolve mappings.
- An edge out of a Loop's **Item** output, or any output with `allows_loop`.
  The Loop hands each item to the loop body itself, so the mapping would be
  skipped.
- A loop feedback edge, which carries the loop body's result back into the
  Loop's **Item** output. The Loop collects that result itself.
- A mapping with `"onMissing": "default"` into a field whose saved value is a
  global variable. See [Reading the field](#reading-the-field).

Other edges into or out of a component in a loop can carry a mapping. The graph
marks every edge that touches a loop as a cycle edge, but the engine still reads
those values through `ComponentVertex._get_result`, which applies the mapping.
For example, `payload.items` can feed a Loop's **Inputs**, and `[-1].text`
can read the last result from its **Done** output.

Each refusal names both components, the field, and the reason. For example:

```text
Cannot map a field from Event Source into Count on Recorder: its Summary output is not JSON or a Table, so it has no fields to map.
```

## Reading the field

During a run, `ComponentVertex._get_result` reads the upstream output, then
`apply_field_mapping` walks the path and converts the value. The walk treats
values the way the canvas shows them:

- `Data` and `Message` become their `data` object.
- A `DataFrame` becomes a list of row objects, so `[0, "id"]` reads the `id`
  column of the first row.
- Other Pydantic models become their dumped fields.

When a component is excluded by a conditional branch, its target receives its
own saved value, unmapped.

A mapped field never loads a global variable, even when the field is set to
one. The edge supplies the value. For the same reason, a mapping with
`"onMissing": "default"` can't fall back to a field whose saved value is a
global variable: the component would receive the variable's name as text. The
engine refuses that edge when it builds the graph:

```text
Cannot map a field from Event Source into Text on Recorder: its saved value is a global variable, and a mapping can't fall back to a global variable. Choose to stop with an error when the field is missing.
```

A field set to load a global variable but with no variable selected can still
fall back. Its saved value is empty.

## Converting the value

| Kind | Accepts | Result |
| --- | --- | --- |
| Text | Text | Unchanged. |
| | `null` | `""`. |
| | `true`, `false` | `"true"`, `"false"`. |
| | Number, object, or list | Compact JSON, such as `{"a":1}`. |
| | Any value, for a `MessageInput` | A `Message` holding that text. |
| Whole number | Whole number | Unchanged. |
| | Number with no fraction, such as `4.0` | `4`. |
| | Numeric text, such as `"42"`, `" 42 "`, or `"1e3"` | The whole number. |
| Number | Whole number or number | A float. |
| | Numeric text, such as `"2.5"` | The float. |
| True or false | `true`, `false` | Unchanged. |
| | `"true"` or `"false"` in any case | The boolean. |
| JSON | Object | `Data` with that object. |
| | Any other value | `Data` with `{"result": value}`. |
| Table | List of objects, including an empty list | A `DataFrame`. |
| Message | Any value | A `Message` whose text follows the Text rules. |

A field that accepts several kinds picks one for each value, in this order:

1. A list of objects, including an empty list, becomes a Table when the field
   accepts a Table.
2. An object becomes JSON when the field accepts JSON.
3. Text, a number, `true`, `false`, or `null` becomes a Message when the field
   accepts a Message.
4. Any other value becomes JSON, as `{"result": value}`, when the field accepts
   JSON. Otherwise it becomes Message text.

So `payload.items`, a list of objects, reaches Parser or Loop as a table with
one row per item, and `payload.text` reaches Chat Output as a message.

Anything else stops the run, even with `"onMissing": "default"`, because the
field is present but holds the wrong kind of value. Booleans are never numbers.
Infinity and NaN are never numbers. Nested values that aren't JSON, such as
dates or NumPy numbers, are converted with Langflow's serializer first.

## Error messages

A missing field stops the run and says where the path broke:

```text
Could not map `payload.data.to` from Event Source into Text on Recorder. In this run, `payload.data` has no field `to`. Fields present: from, count, ratio, flag, profile.
```

The last sentence depends on where the path broke:

```text
`payload.items` has 2 items, so there is no item [2].
`items` is a list, so it has no field `id`. Choose an item first, such as `items[0].id`.
`data` is an object, so it has no item [0]. Fields present: id.
`x` is text, so it has no field `y`.
```

A trigger with no event, such as a canvas run that the trigger didn't start,
gets its own message. The engine never falls back to a stored sample.

```text
Could not map `payload.data.from` from Inbound Webhook into Inputs on Text Output. In this run, Inbound Webhook has no trigger event, because the run was not started by the trigger. Run the flow from its trigger, or with a captured event, to read this field.
```

A value of the wrong kind names what was expected and what arrived:

```text
Could not map `payload.items[0].id` from Event Source into Count on Recorder: expected a whole number, got text `first`.
```

The quoted value comes from the source's raw output, which isn't masked the way
its displayed results are. Before quoting it, the engine masks every secret the
source component tracks, such as its password inputs, and then shortens the
text. A secret in the value appears as `**********`.

## Mapping a field on the canvas

The canvas follows the rules in
[Which connections can carry a mapping](#which-connections-can-carry-a-mapping).
`src/frontend/src/utils/field-mapping.ts` mirrors the engine's eligibility,
path, and conversion rules, and its tests mirror the engine's case tables. When
the engine rules change, change both.

### Connecting

Drag from a structured output to an input handle:

- When the output's types already match the input, the edge passes the whole
  output, as before. No picker opens.
- When the types don't match but the input can take a mapped value, the canvas
  accepts the drop and opens the field picker. The edge is added only when you
  choose a field. **Cancel** adds nothing.
- Otherwise the canvas refuses the connection, as before.

Moving the target end of a mapped edge to another input keeps its mapping when
that input can take a mapped value. Moving its source end to another output
drops the mapping, because the path belongs to the old output. If the new
connection then needs a field, the picker opens. The old edge stays as it was
until you save, so **Cancel** keeps it, and undo after saving brings it back.

### The field picker

The picker is a dialog that names the output, the source component, the input,
and the target component.

- **Latest output** shows the source's most recent canvas output as a tree,
  three levels open. Select a row with the mouse or the keyboard to fill the
  path. The whole output can't be selected. When the source hasn't run, the
  picker says so, and you type a path instead.
- **Field path** takes the same notation that messages use, such as
  `payload.items[0].id`, `headers["x-id"]`, or `items[-1]`. The picker explains
  a path it can't read, a list item written as `.0` instead of `[0]`, or a path
  longer than 32 parts.
- **List items** appears for each list index in the path. Change the number, or
  select **Last item** to store `-1`.
- The preview shows the value in the latest output and what a run would pass to
  the input. It warns when the latest output lacks the field, when the value
  can't become the input's kind, and when an object or list reaches a text
  input as JSON text. Warnings never block saving, because the next run's value
  may differ.
- **If the field is missing** sets `onMissing`. **Use this field's value** is
  unavailable for a field that loads a global variable.

The picker reads the sample from the flow's build results. The flow never
stores it. A `Data` nested inside the output shows as its fields, because a run
reads it that way.

### Seeing and changing a mapping

- A path chip, such as **Webhook · Data · payload.data.from**, appears on the
  mapped input on the component and in the inspection panel. Select it to edit
  the mapping. The chip shows a warning icon, with the reason in its tooltip
  and accessible name, when the latest output lacks the field or holds a value
  the input can't take.
- A label at the middle of a mapped edge shows the path. A path longer than 24
  characters shows its last two parts, such as `…[0].phone`. The tooltip shows
  the full path. Select the label to edit the mapping.
- The edge's context menu offers **Edit field** on a mapped edge and **Use
  whole output** when the edge could pass the whole output. On an edge that
  passes a whole output into an input that can take one field, it offers **Map
  a field**.
- The edge's accessible name says which field it passes, such as "Edge from
  Webhook to Send SMS, passing payload.data.from".
- The edit dialog has **Save**, **Use whole output** when the types match, and
  **Remove connection**. Each change can be undone.

On a locked flow or a read-only shared flow, the chip and label stay visible
but can't be selected, and the context menu offers only **Delete**.

### Mapping into a field without a handle

Text, whole number, number, and true or false fields, such as a `StrInput`,
`IntInput`, `FloatInput`, or `BoolInput`, have no handle, so nothing can be
dragged onto them. Each one shown on the component that can take a mapped
value has a **Map a field** button, a braces icon, next to its label. The
button doesn't appear on a locked flow or a read-only shared flow, or on a
field that can't take a mapped value, such as a secret or a dropdown.

Select the button to open the field picker. The picker first asks for the
**Output to read from**. It lists each JSON or Table output on the canvas that
could feed the field, as **Component · Output**:

- Only outputs that show a handle are listed. On a component whose outputs
  share one handle, that is the selected output.
- A component that takes its input from this one isn't listed, because the
  connection would close a loop. A loop through a Loop component is allowed,
  as it is when you drag a connection.
- When no output qualifies, the picker says so and offers only **Close**.

Changing the output keeps the typed path and updates the latest output and the
preview. **Map field** adds the mapped edge, which can be undone.

While a mapped edge targets the field, the field shows a handle so the canvas
can draw the edge. Its value can't be edited, as for any connected field, and
the path chip replaces the **Map a field** button. The handle goes away with
the edge. Removing the connection, undo, or deleting the source component
restores the plain field and its saved value.

The handle has the same ID the field would have if it always showed one:

```json
{ "fieldName": "chunk_size", "id": "SplitText-abc12", "inputTypes": null, "type": "int" }
```

`inputTypes` is `null` or `[]`, as the field's template declares it. The
engine reads both as no input types, and `cleanEdges` builds the same ID when
the flow loads, so the edge survives saving, reopening, exporting, and
importing.

### Copying and comparing flows

Copying and pasting components keeps the mapping of each copied edge. Grouping
components keeps the mapping of each edge it reconnects.

The dialog that compares two versions of a flow lists a changed mapping on an
edge that both versions have, such as "Webhook to Send SMS link now passes
payload.items[0].to instead of payload.data.from." A mapping added or removed
reads as passing "the whole output". Choosing the change takes that version of
the edge.

## Saving, caching, and resuming

- `Edge.__eq__` and the edge hash include the mapping, so two edges between the
  same handles with different paths both survive graph construction.
- Pickled and cached graphs keep the mapping. An edge pickled before this change
  restores with no mapping.
- `Graph.dump()` and checkpoints keep `fieldMapping` in the edge data, so a run
  resumed after a pause resolves the mapping again against the restored source
  value.
- A frozen consumer reuses its cached result, which holds the value mapped in
  the run that filled the cache. A frozen trigger replays its cached event.

## `lfx validate`

At level 3, `lfx validate` checks each mapped edge instead of comparing output
and input type names. A mapped edge never produces a type mismatch warning. It
produces an error for each refusal the engine makes when it builds the edge:

- The mapping is malformed or uses a newer version.
- The edge uses legacy `baseClasses` handles, or the source's template `_type`
  isn't `Component`.
- The edge leaves an output with `allows_loop`, or feeds a result back into a
  loop.
- The source output isn't JSON or a Table.
- The target field can't receive a mapped value.
- The mapping falls back to a field whose saved value is a global variable.

The validator reads only the flow file, so it can't report problems that
depend on a run's values, such as a missing field or a value of the wrong kind.

## Compatibility

Flows with mappings need Langflow 1.15 or later. The flow format version
doesn't change. An older runtime ignores `fieldMapping`. On an edge whose types
already match, it passes the whole output. On any other edge, it refuses the
connection as having invalid handles.

## Limitations

- One path per edge. Paths can't use wildcards or collect values from every
  item of a list.
- Mappings into dropdowns are not supported.
- The picker's sample is the source's latest canvas output. A trigger that
  hasn't run on the canvas offers no sample, so you type the path.
- The Python API (`component.set(...)`) can't create a mapping.
- Output shapes are not declared, so renaming a key in a component's output
  breaks mappings only at run time.
