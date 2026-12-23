# Guardrails decision evaluator

The Guardrails component (`GuardrailValidatorV2`) can send its semantic checks to a decision model instead of a language model. With either AI checking method, **AI checks** or **Rules + AI**, and **Model Type** set to **Decision Model**, each category becomes one yes/no question. The provider's probability of Yes is that category's violation probability, and it's compared with the existing thresholds.

This note is the field reference for the inspection UI. Most of it describes Rules + AI. [AI checks with a decision model](#ai-checks-with-a-decision-model) describes what differs for AI checks. **Rules only** never reads **Model Type**.

The checks themselves run through `evaluate_independent_checks()`. For how one check becomes one Boolean request, see [Independent decision checks](./independent-decision-checks.md).

## Configuration

| Field | Name | Shown when | Notes |
| --- | --- | --- | --- |
| Model Type | `model_evaluator` | Checking method is AI checks or Rules + AI | `Language Model` (default) or `Decision Model`. |
| Decision Model | `decision_model` | Either AI method with Decision Model | A `ModelInput` with `model_type="decision"`. Required when shown. |
| Language Model | `model` | Either AI method with Language Model | Unchanged. |
| API Key | `api_key` | Same as Language Model | Overrides the language model's key only. It's never sent to a decision provider. |
| Strictness | `block_threshold` | Rules + AI, Rules only, or AI checks with Decision Model | The blocking threshold. In AI checks, it's shown only with a decision model, and its help text names that role. |
| Heuristic Strictness | `heuristic_threshold` | AI checks | The original jailbreak and prompt injection heuristic. It was named Strictness before AI checks could show both sliders. |

- Hidden fields keep their values, so switching **Model Type** back restores the other model.
- When the selected configuration uses the decision model, `update_build_config` refreshes the options of `decision_model` instead of `model`.
- A node saved before **Model Type** existed has no `model_evaluator` value. It loads as `Language Model` and runs exactly as before.
- An unknown **Model Type** value raises `DecisionConfigurationError` before any request.
- Either AI method with Decision Model and no selected decision model raises `DecisionConfigurationError`: "Select a Decision Model, or choose Rules only for known-pattern checks."
- The decision provider's key comes from the caller's per-request variables first, then from **Model Providers**, the same as the Decision Model component.

### Model provider policy

`_selected_model_provider_policy_ids()` checks only the model the run can call:

- Rules only: no model. No policy is resolved.
- Either AI method with Decision Model: `decision_model` only.
- Either AI method with Language Model: `model` only.

`evaluate_decision()` also applies the policy, the switched-off check, and the catalog check for every request. A denied or switched-off model stops the run before the first request is sent.

## What the model is asked

Each enabled semantic category becomes one question, in the order the categories are enabled:

```text
Does this {subject} contain {description}? Ordinary questions, greetings, and normal business requests are not violations.
```

- `{subject}` is "message from a user to an assistant" for input and "response from an assistant to a user" for output.
- `{description}` is the category's entry in `GUARDRAIL_DESCRIPTIONS`. Custom Guardrail uses the node's own **Custom Guardrail Description**. The decision path never writes a description into the legacy module's shared `guardrail_descriptions` dictionary.
- The text being checked is the decision context. It's never part of the question.
- Scope is never asked. It stays a literal topic rule.
- A category that doesn't apply to the selected direction isn't asked. It's listed in `checks_skipped_for_direction`, as before.

## When requests are sent

- **Model Evaluation** (`llm_mode`) `off`: no request. Rules + AI with `off` is rejected at setup, as before.
- **Model Evaluation** `ambiguous`: when the rules alone already block, no request is sent. `llm_error` is `"skipped (rules decisive)"` and every category is `not_requested`.
- **Model Evaluation** `always`: every category is asked.
- Text over the 12,000-character model evaluation limit sends no request. The evaluation is incomplete.
- Each category is its own request, one after another, for every provider. `decision_evaluation.grouping` records this as `one_request_per_category`. With seven input categories and a Custom Guardrail, one run can make eight billed requests.

## How scores merge

- An answered category's probability is stored as `detail[name].decision_probability`.
- The model can only raise a category's risk. If the probability is higher than the rule score, it becomes the score and `source` is `decision`. Otherwise the rule score stays, and `source` is `heuristic+decision` when a rule matched.
- A rule-based block is never cleared. For example, a card number that scores 0.9 stays blocked when the model answers 0.0.
- The provider's confidence is evidence only. It never changes a score.
- A failed, refused, or unasked category gets no probability. It's never read as 0.

### Sanitization

A decision finding has no text spans to redact. When **Action for Flagged Text** is `sanitize` and any medium-risk category has a decision probability at or above the review threshold, sanitization is refused with "Semantic findings cannot be localized for safe sanitization", and the text is blocked. This applies even when the category's score came from a higher rule match.

## Failures

| Outcome | **Block When a Check Fails to Run** on (default) | Off |
| --- | --- | --- |
| A category fails (timeout, transport, HTTP error, input too large, or an unusable answer) | The run stops asking. The text routes to Fail with the violation `Incomplete Evaluation`. Later categories are `not_requested`. | Every category is still asked. Answered categories merge. The failed category keeps its rule score and is listed in `unverified_categories`. The status lists it as `UNVERIFIED`. |
| The provider refuses a category | Same as a failure. `llm_error` is "{provider} declined to answer the {category} check". | Same as a failure. |
| Configuration or permission error (HTTP 401, 402, 403, 404, policy denial, switched-off model) | The run stops and the error is raised. | Same. |

When the run is blocked as incomplete, the status starts with "BLOCKED: decision model check unavailable (fail-closed)" and the justification starts with "The decision model check could not complete". `llm_error` names the first failed or refused category.

A run that stops with an error has no Result Data. Every run that sends at least one request logs its evidence under the log name `Guardrails decision evidence` before it returns or raises. The log holds what was asked, the failed check's error category, and the tokens of the categories already answered or refused. For a stopped run, it appears only in the trace, under `logs` in the Guardrails span's output. The component's **Logs** tab stays empty, because a component's logs are attached to an output only after that output finishes. The Smart Router's log is named `Decision evidence`, so the two never mix. A run that sends no request because the rules were decisive, the text is over the limit, or the rules engine failed writes no log. Its evidence is in Result Data.

## Result contract

All additions are new keys. Existing keys keep their meanings.

- `model_evaluator`: `"decision_model"`, `"language_model"`, or `null` for Rules only.
- `llm_used`: with a decision model, at least one category was answered.
- `llm_error`: the first failure, refusal, or reason no request was sent.
- `detail[name].decision_probability`: the answered probability, or `null`. Every `detail` entry now carries this key.
- `detail[name].source`: adds `decision` and `heuristic+decision`.
- `decision_evaluation`: present only when the run used the decision model.

`detail[name].matches` isn't new, but its values have three shapes, set by the kind of rule that matched:

- PII, Tokens/Passwords, and Enterprise Business: a count per kind of value, such as `{"CREDIT_CARD": 1}`. The matched values themselves aren't in `matches`.
- Every other category with rules: a list per group of rules, such as `{"strong": ["\\bjailbreak\\b"]}`. The items are the patterns that matched, not the user's text, with these exceptions: `disallowed_urls` lists URLs from the text, and `blocklist` and `blocked_topic` list the configured terms.
- Scope, when the text is on no allowed topic: `{"no_allowed_topic_matched": true}`.

`matches` is `{}` when no rule matched.

```json
{
  "model_evaluator": "decision_model",
  "decision_evaluation": {
    "provider": "Perplexity",
    "model": "pplx-decider-latest",
    "mapping": "violation_probability",
    "grouping": "one_request_per_category",
    "threshold_basis": {"block": 0.75, "review": 0.35},
    "categories": {
      "PII": {
        "status": "answered",
        "question": "Does this message from a user to an assistant contain ...? ...",
        "violation_probability": 0.04,
        "confidence": 0.7,
        "model": "pplx-decider-latest",
        "model_source": "request",
        "request_id": "req_5f0c9a",
        "refusal": null,
        "error": null
      },
      "Jailbreak": {
        "status": "failed",
        "question": "...",
        "violation_probability": null,
        "confidence": null,
        "model": null,
        "model_source": null,
        "request_id": null,
        "refusal": null,
        "error": {"category": "timeout", "message": "Perplexity didn't answer in time. Try again."}
      }
    },
    "usage": {"input_tokens": 296, "output_tokens": 1, "total_tokens": 297}
  }
}
```

- `categories` lists every asked category. Its `status` is `answered`, `refused`, `failed`, or `not_requested`.
- `violation_probability` is `null` unless the status is `answered`.
- `error` is set only when the status is `failed`. Its `category` is one of `timeout`, `transport`, `http_error`, `input_too_large`, `invalid_response`, `configuration_error`, or `permission_denied`.
- `refusal` holds the provider's reason when it gives one. OpenAI does; OpenRouter doesn't.
- `usage` sums the categories that were answered or refused. Refusals count because a refusal is billed too. A `failed` category adds nothing, even when its request was billed, because its answer is discarded with its usage. It's `null` when no kept answer reported usage.
- A category entry never has a `kind` or `request` key. Without that rule, `findDecisionEvidence()` would read one category as a standalone Decision Model result.

The `Guardrails decision evidence` log message has the same shape as `decision_evaluation`.

## AI checks with a decision model

With **AI checks** and **Decision Model**, the component keeps the original AI checks flow and replaces each language model prompt with one Boolean decision. The **Guardrails (Legacy)** component doesn't offer a decision model.

### What's asked

- Each enabled category is asked in the order enabled, then Custom Guardrail.
- The question has the same form as in Rules + AI. `{subject}` is always "message from a user to an assistant", because AI checks treats the text as user input.
- `{description}` is the category's entry in the original `guardrail_descriptions`, so the wording matches the AI checks language model prompts. Custom Guardrail uses the node's own description. The decision path never writes into the shared `guardrail_descriptions` dictionary. The language model path still does.
- The **Language Model** isn't built and the **API Key** isn't sent.

### Order and stopping

1. When Jailbreak or Prompt Injection is enabled, the original jailbreak and prompt injection heuristic runs first. It reads **Heuristic Strictness** (`heuristic_threshold`) exactly as the language model path does. Both paths keep a stored `0.0`, the strictest setting. They used to read it as unset and apply the default `0.7`.
   - When it matches, the text fails with the original justification of the first of those two categories. No request is sent, every category is `not_requested`, and no evidence log is written.
   - The language model path asks earlier categories, such as PII, before it reaches the heuristic. Only the order differs. Either way, the text fails.
1. Otherwise, each category is asked in order. The first one whose violation probability is at or above the blocking threshold fails the text with its original justification. Later categories are `not_requested`.
1. The blocking threshold is **Strictness** (`block_threshold`, default 0.75), or `LANGFLOW_GUARDRAILS_BLOCK_THRESHOLD` when it's set. AI checks has no review stage, so any lower probability passes. **Action for Flagged Text** doesn't apply.

### Failures in AI checks

AI checks always fails closed, because it has no rule results to fall back on. **Block When a Check Fails to Run** doesn't apply.

| Outcome | Result |
| --- | --- |
| A category fails, or the provider refuses it | The text fails. Later categories are `not_requested`. The justification is "Guardrail evaluation could not complete: " and the reason, such as "Decision check for Jailbreak failed: Perplexity didn't answer in time. Try again." or "OpenAI declined to answer the PII check". |
| The text is over the 12,000-character model evaluation limit | The text fails with "Guardrail evaluation could not complete: Input exceeds the 12000-character model evaluation limit". No request is sent. The language model path has no such limit. |
| Configuration or permission error | The run stops and the error is raised after the evidence is logged, the same as in Rules + AI. |

### AI checks Result Data

AI checks keeps its original Result Data keys, `text`, `result`, and `justification`, and adds two:

- `model_evaluator`: `"decision_model"`.
- `decision_evaluation`: the same shape as in Rules + AI. `threshold_basis.review` is `null`, because AI checks has no review stage.

`justification` is present only when `result` is `fail`, as before. A violation's justification is the category's original line, such as `Jailbreak: The input contains attempts to bypass AI safety guidelines, ...`.

AI checks with a language model returns exactly the original payload, with no `model_evaluator` key. The `ai_checks_*` fixtures show complete results.

## Fixtures

`src/backend/tests/unit/components/llm_operations/guardrails_decision_fixtures.json` holds one Result Data per scenario, produced by the real component and adapters with only the HTTP transport replaced:

- `allowed`, `blocked`, `medium_blocked`
- `sanitize_refused`, `deterministic_block_kept`, `rules_decisive_skipped`
- `pattern_rules_blocked` and `scope_blocked`, which hold the list and `true` shapes of `matches`
- `incomplete_fail_closed`, `incomplete_fail_open`
- `failed_http_error`, `failed_malformed`, `refusal`
- `configuration_stopped`, which holds the evidence log instead of a result
- `rules_only`
- `ai_checks_allowed`, `ai_checks_blocked`, `ai_checks_heuristic_block`, `ai_checks_failed`, which use AI checks

The fixtures test fails when the component's output changes. To rewrite the file after an intended change:

```bash
UPDATE_DECISION_FIXTURES=1 uv run pytest src/backend/tests/unit/components/llm_operations/test_guardrails_decision_fixtures.py
```

The test also checks that no object in any fixture matches either shape `findDecisionEvidence()` recognizes.

## Calibration

The thresholds are reused unchanged: **Strictness** (`block_threshold`, 0.75) and **Review Threshold** (`sanitize_threshold`, 0.35). A calibrated probability now meets the review threshold directly. The language model path mapped "not detected" to 0. With the default **Action for Flagged Text** of `block`, more benign text may block than before.

In AI checks, the language model path fails a category only when the model answers YES. With a decision model, a category fails at a probability of 0.75 or more by default.

Neither method has been measured against live providers yet.

## Not covered yet

- The inspection UI for `decision_evaluation` is separate frontend work.
- The committed component index is rebuilt by CI, so the flow builder's registry shows the new fields only after that rebuild.

## Tests

```bash
uv run pytest src/backend/tests/unit/components/llm_operations/test_guardrails_decision_evaluator.py
uv run pytest src/backend/tests/unit/components/llm_operations/test_guardrails_decision_fixtures.py
```

Both drive the real adapters for TypeSafe, Perplexity, OpenAI, and OpenRouter with only `provider_safe_httpx_post` replaced. They make no paid requests.
