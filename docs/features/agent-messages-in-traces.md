# Agent messages in traces

An agent gives its whole conversation to each of its steps. The native trace
saves the input of each step. To avoid saving the same messages again and again,
a step keeps only the messages that the step before it doesn't have.

## What a step saves

A step that starts with all the messages of the step before it leaves them out.
`messages_in_earlier_steps` says how many it left out:

```json
{"messages": ["question"]}
{"messages_in_earlier_steps": 1, "messages": ["tool call", "tool result"]}
```

The "Chain Start" entries in the log of an **Agent** component work the same way.

These parts of a trace are saved whole:

- The first step of an agent. If the run continues a saved conversation, this
  step has all of its messages.
- A step whose earlier messages were changed or removed, for example by a
  summary.
- A step whose input already has a key with the name `messages_in_earlier_steps`.
  Use another name in the state of your agent, because a reader can mistake the
  value for the count.
- Model calls, tool calls, and the outputs of all steps.

Traces from before release 1.15 have all the messages in each step.

## Get all the messages of a step

The API returns the steps of an agent as the `children` of one span, in the order
in which they started. Go through the children that have the type `chain` and a
`messages` list in their `inputs`:

- If a step has `messages_in_earlier_steps`, and it is the number of complete
  messages of the step before it, put those messages in front of its own.
- Otherwise, its `messages` are complete.

In the log of an **Agent** component, do the same with the "Chain Start" entries
that have the same `parent_run_id`.

## How it works

`leave_out_repeated_messages` in `services/tracing/span_sorting.py` runs just
before a trace is saved. It compares the JSON of the messages, so it leaves out
only what an earlier step of the same trace has. If it raises an error, Langflow
logs the error and tries to save the trace with all the messages in each step.

In a saved trace, only the start time tells which step came before. A coarse
clock, such as the one that Python 3.12 or earlier uses on Windows, can give two
steps the same start time. The later step is then saved with a start time that
is one microsecond later.

`test_native_repeated_messages.py` runs an agent, puts the messages back, and
compares them with the input that LangChain gave to each step.
