# List inputs after a skipped branch

An **If-Else** or **Smart Router** skips everything after the output it didn't take. Before this change, that included a component with a list input that other components still fed. For example, an **LLM Selector** with three models didn't run when an **If-Else** skipped one of them. The run ended without an answer or an error.

A list input takes whatever its sources send, so the component now runs on the sources that are left.

## Rule

A component after a skipped output keeps running when both of these are true:

- The skipped output reaches it only through list inputs, such as **Language Models** on the LLM Selector or **Tools** on an Agent.
- Each of those list inputs still has a source that isn't skipped, by this router or by another one.

Everything after that component runs too, unless something else skips it.

A component stays skipped when it loses a single-value input, or every source of a list input.

As before, a component that another output of the same router also reaches always runs.

## What the list input receives

The list leaves out each skipped source. When an If-Else or Smart Router connects directly to a list input, the list also leaves out the blank message of the output it didn't take.

A run that pauses and resumes keeps leaving out that blank message, because the checkpoint saves which outputs each router didn't take.

In a loop, a source can run on one pass and be skipped on a later one. The list then leaves out the earlier result, unless the router's taken output also reaches the component. For example, when an If-Else ends a loop, a component after the loop still gets the last result from inside it.

## Where the rule doesn't apply

- **Guardrails, Human Input, Loop, and other components that only call `stop()`.** Everything after the output they stop stays skipped. A stopped Guardrails output must keep blocking what comes after it.
- **Inside a loop.** An If-Else ends a loop by skipping the way back to itself. A component that leads back to the router stays skipped, even when its list input has other sources.

## Implementation

The rule lives in the graph engine, in `Graph._still_fed_through_lists` (`src/lfx/src/lfx/graph/graph/base.py`), because saved flows keep the router code they were built with. The engine recognizes the two routers by component type: `ConditionalRouter` and `SmartRouter`.

A kept component can lose the only source that would have started it. So when the router completes, the engine also considers the components it kept.

## Tests

- `src/lfx/tests/unit/graph/test_list_input_branch_skip.py` covers the rule and each exception.
- `src/lfx/tests/unit/graph/checkpoint/test_resume_round_trip.py` covers a list input after a resume.
- `src/backend/tests/unit/graph/graph/test_llm_selector_candidates.py` runs an LLM Selector with one model on the branch that wasn't taken, in both judge modes.
