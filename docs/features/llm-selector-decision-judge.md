# LLM Selector decision judge

The LLM Selector can choose its model in two ways. In **Language Model** mode, the default, a judge LLM returns the index of a model, as in earlier releases. In **Decision Model** mode, a decision model rates how likely each connected model is to be the best choice for the input. The selector then applies an explicit policy: it uses the most likely model only when that model is sure enough, and otherwise follows the builder's **Selection Failure Action**.

This note records the design and the evidence contract that the inspection view reads. It is not a user guide. User docs for the component live in `docs/docs/Components/llm-selector.mdx`.

## Inputs

All new fields have defaults, so a saved LLM Selector behaves as it did before. After the update, **Judge Mode** is **Language Model** and nothing else changes.

| Name | Type | Default | Shown when | Notes |
|---|---|---|---|---|
| `judge_mode` | Dropdown: "Language Model", "Decision Model" | "Language Model" | Always | Refreshes the form. An unknown value raises `DecisionConfigurationError`. |
| `decision_model` | `ModelInput(model_type="decision")` | Empty | Decision Model mode, required | The same picker as the Smart Router. |
| `minimum_probability` | Float from 0 to 1, blank kept as blank | 0.5 | Decision Model mode, required | A blank value stops the run; it never means 0. |
| `selection_failure_action` | Dropdown: "Stop with error", "Use fallback model" | "Stop with error" | Decision Model mode, required | Covers unsure answers, ties, refusals, and evaluation errors. |
| `fallback_model` | Handle for a `LanguageModel` | None | The action is "Use fallback model", then required | Must come from a node that is also connected to **Language Models**. |
| `decision_timeout` | Float, more than 0 and at most 300 seconds | 60 | Decision Model mode, advanced | Separate from the OpenRouter **API Timeout**. |

In Decision Model mode, **Judge LLM** and **Fallback to First Model** are hidden, and **Judge LLM** is not required. In Language Model mode, the new fields are hidden.

`update_build_config` and `update_frontend_node` share one `_show_fields` helper. A code update rebuilds the node from the class, which shows Language Model fields, so `update_frontend_node` applies the saved mode's fields again.

The component's provider policy gate drops `decision_model` in Language Model mode. A decision model saved before the builder switched back never blocks a Language Model run.

In Decision Model mode, the gate drops `decision_model` too, and the selection checks the decision provider itself. The gate runs before the component starts, so a block there would leave no evidence. A frozen selector keeps the gate, because it can answer from cache without selecting. A block on a frozen selector stops the run without evidence.

## Candidate identity

Each model connected to **Language Models** is a candidate. A candidate's ID is the ID of the node that built it, for example `LanguageModelComponent-a1B2c`. When one node connects two or more outputs to **Language Models**, each output is its own candidate, with the ID `<node ID>:<output name>`, for example `DualModel-x1Y2z:fast_model`. The ID stays the same across runs, edge reordering, and export. It changes only when that node or its connections are replaced.

The selector reads the edges into **Language Models** and matches each model it received to the source node output that built it, by object identity. The list input skips a node that was excluded and never built, so a position in the list can't name a node. The graph tests prove that the list input hands over the same objects that the model nodes built, including both outputs of a node with two models.

A **Fallback Model** edge is matched by its node and output, so it picks the right model of a node with several.

Without a graph, such as in direct Python use, candidate IDs are `model_1`, `model_2`, and so on, in list order. The fallback is then matched by object identity.

A candidate's label is its model name. When labels clash, ignoring case, the selector adds the node's display name, then the last part of the node ID, then the full node ID, so every label is unique.

A candidate's policy identity is its provider and model names. The selector reads them from the source node's settings, never from its secrets: the unified Language Model's `model` selection and its overrides, or the provider and model inputs of a legacy provider node. A custom model node with no readable identity has the provider `null` and is not checked against model policy.

## Eligibility

The selector checks candidates in this order, before any decision call. The decision model never sees an ineligible candidate.

1. **Not a language model.** A value with no `invoke` or `ainvoke` method stops the run with `DecisionConfigurationError`. The message names the node.
2. **Unavailable.** A node that feeds **Language Models** but didn't run is recorded with the status `unavailable` and the reason `excluded`, when a router excluded it, or `not_built`. Its provider and model come from the node's settings. It is left out of the request. The selector runs as long as another connected model runs, even when the router reaches it only through the excluded node. See `skipped-branch-list-inputs.md`. An excluded node can still hold a model from an earlier run, such as an earlier loop pass, and the list input passes that model on. The selector drops that model and records the node once, as `unavailable` with the reason `excluded`.
3. **Blocked by model policy.** One `USE` policy snapshot covers every candidate's provider, and each model name is checked with `require_model(..., model_type="llm")`. A block stops the run, even when a fallback is set, before any billed call. The candidate's status is `blocked`. In a flow, a model node checks the policy itself before it runs. A model that is already blocked stops the run on its own node, before the selector starts, and there is no selector evidence. The selector records `blocked` only for a policy that changes during the run, or for a node that doesn't check it.
4. **Duplicates.** The same node output connected twice is one candidate.

Then:

- With no eligible candidate, the run stops with `DecisionConfigurationError`.
- When the action is "Use fallback model", the fallback must be connected, must be a candidate, and must be eligible. Otherwise the run stops with `DecisionConfigurationError` that names the fix, before any decision call.
- When policy blocks the decision model's provider, the run stops with `permission_denied` at the stage `judgment`, before any decision call. This applies even when one candidate is left.
- With exactly one eligible candidate, the selector uses it without a decision call. The reason is `only_eligible_candidate` and the selection source is `only_candidate`.

## Judgment

The request is a Choice decision. Its options are the eligible candidates, with the node ID as the option ID and the label as the option label.

- **Question.** A fixed sentence from the **Optimization** preference, for example "Which model should answer this input? Prefer a balance of quality, speed, and cost." It is not editable in this release.
- **Context.** The full input. The 1,000-character preview that Language Model mode uses is not applied. A provider that rejects the input as too large raises `DecisionEvaluationError(category="input_too_large")`, which the policy handles.
- **Descriptions.** With **Use OpenRouter Specs** on, a short summary of the model's OpenRouter specs: context length, prompt and completion price per million tokens, and modalities, capped at 500 characters. Otherwise empty.
- **Call.** `evaluate_decision` runs in a worker thread through `asyncio.to_thread`, because it makes a synchronous HTTP request. It uses only the decision provider's own key. A candidate's key is never sent.

Selection runs once per build and is cached. **Output**, **Selected Model Info**, and **Routing Decision** all read that one selection. Only **Output** generates an answer.

## Selection policy

The selector uses the shared rule in `lfx.base.models.decisions.policy` (see `decision-acceptance-policy.md`), with **Minimum Probability** as the threshold for every candidate.

| Outcome | Reason | "Stop with error" | "Use fallback model" |
|---|---|---|---|
| The top candidate is at or above the threshold | `accepted` | The winner answers | The winner answers |
| The top candidate is below the threshold | `below_minimum_probability` | Raises `ModelSelectionUncertainError` | The fallback answers |
| Two or more candidates tie at the top | `tied_top_probability` | Raises `ModelSelectionUncertainError` | The fallback answers |
| The decision model declines to choose | `refusal` | Raises `DecisionEvaluationError(category="refusal")` | The fallback answers |
| Timeout, network failure, HTTP error, oversized input, or invalid answer | `evaluation_error` | Raises the `DecisionEvaluationError` | The fallback answers |
| Missing key, switched-off model, or invalid settings | `configuration_error` | Stops | Stops |
| Rejected key, or the decision model or a candidate blocked by policy | `permission_denied` | Stops | Stops |

The provider adapter rejects an invalid answer, such as missing or extra option IDs, a chosen option that isn't the most likely, or probabilities that don't add up to 1, as `invalid_response`. An invalid answer never selects the first model.

`ModelSelectionUncertainError` is a `RuntimeError` with a `reason` attribute. Its message names the most likely model, its probability, and the threshold, and says how to fix the run.

When the fallback answers, the evidence keeps the reason that led to it, and `selection_source` is `fallback`.

## Generation

- Before the selected model runs, the selector checks its policy identity again with a fresh snapshot, because the policy can change during judgment. A block raises the policy error, and the evidence records the error stage as `generation`.
- The model runs through `get_chat_result` in a worker thread, with the workflow's callbacks and a token usage callback. The worker thread copies the context, so tracing still records the call.
- Any failure raises `ModelSelectionGenerationError`, a `RuntimeError` with `candidate_id` and `selection_source` attributes and the original error as its cause. The message says why the model was chosen, for example "The selected model gpt-4o-mini failed to answer: ... The decision model chose it with probability 0.82."
- A generation failure never runs the fallback and is never retried. The selection policy covers selection only.
- The node's token usage is the decision tokens plus the generation tokens. A refusal's tokens count too. When generation fails, the decision tokens still count. The evidence keeps the two separately.

## Evidence contract

The selector builds one evidence object per build. It is a superset of the Smart Router's decision evidence, so the existing inspection view reads the candidates, the probabilities, and the chosen model without changes.

The selector publishes the evidence in three places:

- A log named "Decision evidence", written once per build, including a stopped run. The inspection view looks for this name.
- The artifact of each message output, as `raw.decision`, with `raw.message` holding the message. This matches the Smart Router.
- The `decision` key of **Selected Model Info**.

Error messages pass through the component's secret sanitizer before they reach the evidence.

This example uses a threshold of 0.6. The top model, at 0.55, falls short, so the builder's fallback answers.

```json
{
  "producer": "llm_selector",
  "kind": "choice",
  "question": "Which model should answer this input? Prefer a balance of quality, speed, and cost.",
  "options": [
    {"id": "LanguageModelComponent-a1B2c", "label": "gpt-4o-mini", "description": "Context 128000 tokens; $0.15 per 1M prompt tokens; $0.6 per 1M completion tokens"},
    {"id": "LanguageModelComponent-d3E4f", "label": "claude-sonnet-4", "description": ""}
  ],
  "candidates": [
    {"id": "LanguageModelComponent-a1B2c", "label": "gpt-4o-mini", "provider": "openai", "model": "gpt-4o-mini", "status": "eligible", "status_reason": null},
    {"id": "LanguageModelComponent-d3E4f", "label": "claude-sonnet-4", "provider": "anthropic", "model": "claude-sonnet-4", "status": "eligible", "status_reason": null},
    {"id": "LanguageModelComponent-x9Y8z", "label": "llama3", "provider": "ollama", "model": "llama3", "status": "unavailable", "status_reason": "excluded"}
  ],
  "minimum_probability": 0.6,
  "route_thresholds": {"LanguageModelComponent-a1B2c": 0.6, "LanguageModelComponent-d3E4f": 0.6},
  "error_action": "Use fallback model",
  "fallback_candidate": "LanguageModelComponent-a1B2c",
  "reason": "below_minimum_probability",
  "top_outcome": "LanguageModelComponent-d3E4f",
  "applied_threshold": 0.6,
  "selection_source": "fallback",
  "activated_branch": "LanguageModelComponent-a1B2c",
  "result": {"kind": "choice", "provider": "TypeSafe", "model": "jev-1.13.0", "model_source": "response", "status": "success", "probabilities": {"LanguageModelComponent-a1B2c": 0.45, "LanguageModelComponent-d3E4f": 0.55}, "usage": {"input_tokens": 220, "output_tokens": 1, "total_tokens": 221}},
  "error": null,
  "judgment": {"duration_ms": 412, "usage": {"input_tokens": 220, "output_tokens": 1, "total_tokens": 221}, "error": null},
  "generation": {"status": "success", "candidate_id": "LanguageModelComponent-a1B2c", "duration_ms": 1830, "usage": {"input_tokens": 180, "output_tokens": 332, "total_tokens": 512}, "error": null}
}
```

### Fields

Every key is always present. A key that doesn't apply holds `null`, an empty list, or an empty object.

| Field | Meaning |
|---|---|
| `producer` | Always `llm_selector`. Tells the selector's evidence apart from the Smart Router's. |
| `kind` | Always `choice`. |
| `question` | The question sent to the decision model. |
| `options` | The eligible candidates as sent: `id`, `label`, and `description`. Empty when the run stopped before eligibility finished. |
| `candidates` | Every connected model: `id`, `label`, `provider` (stable provider ID or `null`), `model`, `status`, and `status_reason`. |
| `minimum_probability` | The validated threshold. |
| `route_thresholds` | The threshold for each option ID. Every value equals `minimum_probability`. |
| `error_action` | The **Selection Failure Action** value. |
| `fallback_candidate` | The fallback's candidate ID when the action is "Use fallback model", otherwise `null`. |
| `reason` | Why this model was chosen, or why the run stopped. See the reasons below. |
| `top_outcome` | The most likely option ID. `null` on a tie, or when no answer came back. |
| `applied_threshold` | The threshold checked against `top_outcome`. |
| `selection_source` | `decision`, `fallback`, or `only_candidate`. `null` when the run stopped during selection. |
| `activated_branch` | The candidate ID that answers, or would have answered. |
| `result` | The decision result as the provider adapter returned it, without empty fields. `null` when no answer came back. |
| `error` | `null`, or `{"stage", "category", "message"}`. The error that stopped the run, or, when the fallback answered after a failed decision call, that call's error. |
| `judgment` | `{"duration_ms", "usage", "error"}` for the decision call. `error` is `null`, or the same shape as the top-level `error` when the call failed. `null` when no call was made. |
| `generation` | `{"status", "candidate_id", "duration_ms", "usage", "error"}`. `status` is `success` or `error`, and `error` holds the generation failure. `null` when no generation ran, such as when only the info outputs are connected. |

Candidate statuses:

| `status` | `status_reason` | Meaning |
|---|---|---|
| `eligible` | `null` | Offered to the decision model. |
| `unavailable` | `excluded` or `not_built` | The node didn't run. |
| `blocked` | `model_provider_policy` | Model policy blocks this provider or model. |
| `invalid` | `not_a_language_model` | The node sent something that isn't a language model. The run stops. |

Reasons: `accepted`, `below_minimum_probability`, `tied_top_probability`, `refusal`, `evaluation_error`, `configuration_error`, `permission_denied`, and the new `only_eligible_candidate`. A generation failure keeps the selection's reason and sets `error.stage` to `generation`. Each stage also keeps its own error, so when the decision call fails and the fallback then fails to answer, `judgment.error` still holds the decision call's category, such as `timeout`, while `error` and `generation.error` hold the generation failure.

Error stages: `eligibility` (settings and candidate checks), `judgment` (the decision call and the policy), and `generation` (the policy check again and the model call). Error categories are the adapter's categories (`timeout`, `transport`, `http_error`, `input_too_large`, `invalid_response`, `refusal`), plus `uncertain`, `configuration_error`, `permission_denied`, `generation_error`, and `unexpected_error` for any other exception during selection.

### What the inspection view needs

The inspection view already recognizes this evidence, because it has `kind`, `options`, and `error_action`. To show everything the selector records, the view needs to:

- Accept the reason `only_eligible_candidate`. Today an unknown reason is shown as no reason.
- Show the judgment and generation stages separately, using `error.stage`, `judgment.error`, and `generation.error`.
- Label `selection_source`: decision model, fallback, or only candidate.

### Fixtures for the inspection view

`src/backend/tests/unit/components/llm_operations/llm_selector_evidence_fixtures.json` holds the evidence the selector logs as "Decision evidence", one entry for each outcome the inspection view shows. Port these into the frontend's parser tests next to the Smart Router fixtures.

| Fixture | Settings | What happens |
|---|---|---|
| `accepted` | Stop with error, OpenRouter specs on | The most likely model answers. Each option has a spec description. |
| `below_minimum_probability_stopped` | Stop with error | The top model is below the threshold. The run stops at `judgment` with the category `uncertain`. |
| `below_minimum_probability_used_fallback` | Use fallback model | The same answer. The fallback answers, as in the example in [Evidence contract](#evidence-contract). |
| `tied_top_probability_stopped` | Stop with error | Two models tie. The run stops at `judgment`. |
| `refusal_used_fallback` | Use fallback model, OpenAI decision model | The decision model declines with a reason. The fallback answers. |
| `invalid_response_stopped` | Stop with error | The answer names a chosen model that isn't the most likely. The adapter rejects it as `invalid_response`. |
| `timeout_used_fallback` | Use fallback model | The decision call times out. The fallback answers, and `error` and `judgment.error` hold the timeout. |
| `permission_denied` | Use fallback model | The provider rejects the key with HTTP 401. The run stops even with a fallback set. |
| `candidate_blocked_by_policy` | Stop with error | Model policy blocks one candidate. The run stops at `eligibility` before any decision call. |
| `fallback_not_connected` | Use fallback model | No fallback is connected. The run stops at `eligibility`. |
| `unavailable_candidate` | Stop with error | An If-Else excluded one model node. It is recorded as `unavailable` and never offered. |
| `only_eligible_candidate` | Stop with error | Only one model ran. It answers without a decision call, so `judgment` is `null`. |
| `generation_error_after_accepted` | Stop with error | The chosen model fails to answer. The run stops at `generation`. |
| `generation_error_after_fallback` | Use fallback model | The decision call times out and the fallback then fails. `judgment.error` keeps the timeout, and `error` and `generation.error` hold the generation failure. |

All fixtures use a threshold of 0.6 and the same two candidates, `LanguageModelComponent-a1B2c` (OpenAI `gpt-4o-mini`) and `LanguageModelComponent-d3E4f` (Anthropic `claude-sonnet-4`), plus `LanguageModelComponent-x9Y8z` (Ollama `llama3`) where a third node is excluded. The fallback is always `LanguageModelComponent-a1B2c`.

`test_llm_selector_evidence_fixtures.py` builds every fixture with the real selector, decision runtime, and provider adapters, with only the HTTP transport replaced. Each error message is the one the adapter or the selector really produces. Durations differ on every run, so the test checks that each is a whole number of milliseconds and then pins it: 412 ms for a decision call, 60000 ms for one that timed out, and 1830 ms for generation. To rewrite the file after an intended change, run:

```bash
UPDATE_DECISION_FIXTURES=1 uv run pytest src/backend/tests/unit/components/llm_operations/test_llm_selector_evidence_fixtures.py
```

The same test checks that every fixture has the shape the inspection view reads as router evidence: `kind`, an `options` list, and `error_action`. It also checks that every reason is one the frontend's `REASONS` list in `decision-evidence.ts` already holds, except `only_eligible_candidate`, which the frontend must still add. The test keeps its own copy of that list, so update both together.

## Outputs

- **Output** answers with the selected model.
- **Selected Model Info** keeps its spec keys and adds `candidate_id`, `provider`, `selection_source`, `reason`, and `decision`, the evidence. When **Output** isn't connected, it runs the selection itself. It never generates.
- **Routing Decision** keeps its text format and adds the judge mode, the candidate ID, the selection source and reason, the decision model, the selected model's probability, and the generation outcome. The decision model line reads `Not called` when no call was made, and `Failed (<category>)` when the call failed and the fallback answered.

## Compatibility

- The class name `LLMSelectorComponent` is unchanged, so saved flows keep working.
- Language Model mode is unchanged. A judge reply that can't be read as a model number, or names a model that isn't connected, still selects the first model whatever **Fallback to First Model** says. The toggle still applies only when the judge or the selected model raises one of the errors `route_to_model` catches.
- The outputs are static, so saved edges need no migration.
- `get_selected_model_info` and `get_routing_decision` are now `async` methods in both modes, because Decision Model mode awaits the selection. The graph awaits them either way, and their Language Model results are unchanged. Code that calls them directly must await them.
- The component index and the backend locale catalog pick up the new fields. The new help text is static, so no dynamic text needs translation keys.

## Measurement

### Judgment overhead

Every Decision Model run records `judgment.duration_ms` and the decision call's token usage in the evidence. Generation is recorded separately in `generation`, so the overhead of judging is the `judgment` entry alone.

`src/backend/tests/unit/components/llm_operations/test_llm_selector_overhead.py` measures it over 20 prompts, from a one-line greeting to a worked proof. Each prompt runs through **Selected Model Info**, which selects a model without generating, so only the decision call costs anything. The report gives the p50 and p95 decision latency, by the nearest-rank method, the decision tokens, and how often each reason occurred. The mean token count covers only the answers that reported usage, and the report says how many did. An unsure or failed answer counts toward the report instead of stopping it.

- The offline tests run the measurement with the HTTP transport replaced, so the measurement code runs in CI.
- The live test sends the 20 prompts to TypeSafe `jev-latest`. It is marked `api_key_required` and runs only when `TYPESAFE_API_KEY` is set. TypeSafe bills each request. Each decision call waits at most 30 seconds, and the test allows 11 minutes in all, so a slow provider still produces a report. The test conftest ends any test after 120 seconds, so the live test skips itself unless `LANGFLOW_TEST_HARD_TIMEOUT=0` is set. To run it and print the report:

```bash
LANGFLOW_TEST_HARD_TIMEOUT=0 uv run pytest src/backend/tests/unit/components/llm_operations/test_llm_selector_overhead.py -m api_key_required -s
```

### Result quality

Quality is measured with native Evals (`LANGFLOW_FEATURE_EVALS=true`), with an `llm_judge` scorer on one dataset:

1. Evaluation A: a flow that always uses the strongest candidate.
2. Evaluation B: the LLM Selector in Language Model mode.
3. Evaluation C: the LLM Selector in Decision Model mode, as an Evals comparison that overrides `decision_model` across TypeSafe `jev-latest`, Perplexity `pplx-decider-latest`, and OpenAI `gpt-6-luna`.

Compare accuracy, cost, and latency across the three. Both procedures need live keys and are billed, so neither has been run yet.

## Tests

- `src/backend/tests/unit/components/llm_operations/test_llm_selector_decision.py` runs the real decision runtime and TypeSafe and OpenRouter adapters, with only the HTTP transport replaced. It covers acceptance, OpenRouter spec descriptions, identity, labels, uncertainty, invalid answers, evaluator failures, refusals, hard failures, eligibility, legacy provider nodes, fallback checks, generation failures, the policy check at generation, the info outputs, Language Model mode, and the build config. It also runs the shared `ComponentTestBaseWithoutClient` checks in Language Model mode.
- `src/backend/tests/unit/graph/graph/test_llm_selector_candidates.py` runs the real graph engine with an If-Else that excludes one model node, and with a node that connects two model outputs. It checks the candidate IDs, the unavailable entry, edge order, a blocked decision provider, and that only the chosen model and its tracing callbacks run.
- `src/lfx/tests/unit/components/test_langchain_callback_forwarding.py` keeps covering Language Model mode, unchanged.
- `src/backend/tests/unit/components/llm_operations/test_llm_selector_evidence_fixtures.py` regenerates the inspection view fixtures and checks their outcomes. See [Fixtures for the inspection view](#fixtures-for-the-inspection-view).
- `src/backend/tests/unit/components/llm_operations/test_llm_selector_overhead.py` checks the overhead measurement offline, and holds the live measurement. See [Judgment overhead](#judgment-overhead).

## Unverified

- Node IDs as option IDs have not been checked against the live OpenAI and Perplexity decision APIs. They use letters, digits, and hyphens, plus a colon and an output name for a node with several model outputs. The TypeSafe adapter accepts them in tests.
- No live decision calls were made. Judgment latency and token overhead are recorded in the evidence, and the live overhead test is ready, but no live numbers exist yet. The quality comparison in [Result quality](#result-quality) hasn't been run.
- Enterprise builds were not run. Both calls go through the OSS policy hooks, so an Enterprise policy plugin applies without changes.
