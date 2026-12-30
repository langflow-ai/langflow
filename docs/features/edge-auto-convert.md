# Automatic type conversion on connections

Unpublished notes on connecting Message, JSON, and Table outputs to inputs that
take a different one of those types, without adding a Type Convert component.

## Stored format

A connection that converts its value is an ordinary edge with one more key in
`edge.data`:

```json
"data": {
  "sourceHandle": { "dataType": "MockDataGenerator", "id": "mock", "name": "dataframe_output", "output_types": ["Table"] },
  "targetHandle": { "fieldName": "input_value", "id": "text", "inputTypes": ["Message"], "type": "str" },
  "autoConvert": { "version": 1, "to": "Message" }
}
```

Both handles keep their real types, so edge IDs and handle matching don't
change. The key is part of the flow, so the canvas, the API, `lfx run`, and
deployments all convert the same way. An edge whose types don't match and that
has no `autoConvert` key is still refused.

`Data` and `DataFrame` are read as `JSON` and `Table`.

## During a run

`ComponentVertex._get_result` converts the upstream value with the functions
that the Type Convert component uses, with **Auto Parse** off. Replacing the
connection with a Type Convert component gives the same result. If an output is
a list, every item is converted, whereas Type Convert reads only the first item.
An output that produced nothing stays empty.

JSON becomes a Message with the object's `text` field, or, without one, the whole
object as compact, valid JSON. `JSON.to_message()` does this, so Type Convert
returns the same text. In versions earlier than 1.15, Type Convert returned Python
syntax, such as `{'active': False}`, for these objects.

If an edge also has a `fieldMapping`, the mapping applies and `autoConvert` is
ignored.

## Which connections can convert

The source output must be a Message, JSON, or Table, and the input must accept
another of them. If the input accepts the source type, nothing is converted. If
it accepts both of the others, the canvas picks the one that keeps more
structure:

| Source | First choice | Second choice |
| --- | --- | --- |
| Message | JSON | Table |
| JSON | Table | Message |
| Table | JSON | Message |

These connections never convert:

- The Loop **Item** output, and the connection that returns a result to it. The
  Loop passes those values itself, without reading the edge.
- Outputs of legacy components, and edges in the legacy `baseClasses` format.

`lfx validate` reports an invalid `autoConvert` as an error at level 3.

## On the canvas

- Dragging a connection over an input that would convert shows what it accepts
  and the conversion.
- A connection that converts has a badge. Hover over the connection or select
  the badge to see the conversion.
- Components cover the badge, as they cover the connection. Move the component to
  reveal it.
- The explanation opens by itself after a conversion is created, until the user
  selects **Got it**. The browser remembers that choice. If a component covers the
  badge, the explanation waits until the badge is revealed.
- **Insert Type Convert component** replaces the connection with the component,
  wired inline. Nodes to the right move if there isn't enough room.
- **Auto-convert types**, in the canvas zoom menu, controls whether new
  connections can convert. It's on by default and saved in the browser.
  Turning it off doesn't change existing connections.

When a component update changes the types at either end, `cleanEdges` updates the
conversion, or removes it if the types now match.

## Limitations

- Converting a Table to a Message needs the `tabulate` package. Langflow
  installs it, but `lfx` on its own doesn't. Type Convert has the same limit.
- The Python API (`component.set(...)`) and the Assistant's connection tools
  don't create conversions.
- Versions earlier than 1.15 refuse these connections as having invalid handles.
