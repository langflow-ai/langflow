# Run supervisor

A long flow can fail because one model call times out or one connection drops. The run supervisor
watches each step of a run and restarts a failed step in place, so the steps before it don't run
again. It also records what it did.

Off by default. Set `LANGFLOW_RUN_SUPERVISOR_ENABLED=true` to turn it on.

## What it does

`Graph.build_vertex` is the one place every execution path builds a step, so the supervisor wraps
the build there. For each step it:

1. Takes a checkpoint of the state an attempt can change, including runtime inputs.
2. Records a probe at each interval while the step runs.
3. Asks the policy what to do if the step fails.
4. Restores the checkpoint, waits for the backoff, and builds the step again.

If the supervisor gives up, the run fails with the step's original error.

## What it doesn't restart

A restart repeats the whole step, so these checks run before the policy, and a custom policy can't
skip them:

- The component type isn't in `run_supervisor_restartable_components`. The default list has only
  `LanguageModelComponent` and `EmbeddingModel`. **Agent** is left out because its tools can write data.
- The step already sent a chat message, as a streaming model does. A restart would send a second one.
- The step already stopped a branch of the flow.
- The step stalled inside a synchronous output method. Python can't stop that thread, so a second
  attempt could run next to the first.

The step timeout applies only to restartable components. Other steps are probed but never stopped.

A human-in-the-loop pause and a cancelled run aren't failures, so the supervisor ignores both.

## Policy

The built-in policy restarts transient failures: timeouts, dropped connections, and HTTP 408, 425,
429, 500, 502, 503, 504, and 529. Any other HTTP status is final. Delays double up to a limit. Each step
has a restart budget, and so does the run. Loop iterations share the budget of the run.

Many model clients retry on their own. Supervisor restarts multiply with those retries.

To use another policy, set `LANGFLOW_RUN_SUPERVISOR_POLICY` to a `package.module:factory` path. The
factory takes no arguments and returns an object with `decide(failure) -> RestartDecision`.

## Settings

| Variable | Default |
|---|---|
| `LANGFLOW_RUN_SUPERVISOR_ENABLED` | `false` |
| `LANGFLOW_RUN_SUPERVISOR_RESTARTABLE_COMPONENTS` | `LanguageModelComponent,EmbeddingModel` |
| `LANGFLOW_RUN_SUPERVISOR_MAX_RESTARTS_PER_STEP` | `2` |
| `LANGFLOW_RUN_SUPERVISOR_MAX_RESTARTS_PER_RUN` | `10` |
| `LANGFLOW_RUN_SUPERVISOR_BACKOFF_S` | `1` |
| `LANGFLOW_RUN_SUPERVISOR_MAX_BACKOFF_S` | `30` |
| `LANGFLOW_RUN_SUPERVISOR_PROBE_INTERVAL_S` | `15` |
| `LANGFLOW_RUN_SUPERVISOR_STEP_TIMEOUT_S` | no limit |
| `LANGFLOW_RUN_SUPERVISOR_POLICY` | built-in policy |

## Audit trail

The events are `probe`, `failed`, `rolled_back`, `restarted`, `recovered`, and `gave_up`. Each record has
the run, flow, and step IDs, the attempt number, the elapsed time, and the root error type. It
never has inputs, outputs, or the error message, because those can hold flow data.

Records go to the application log. `graph.supervisor.history` keeps the newest 1,000 for the
current run. Code that creates its own `RunSupervisor` can pass other sinks.

## Limits

- Checkpoints are in memory. If the process stops, the supervisor can't continue the run.
- Values a component wrote to the shared graph context before it failed stay there.
