# Independent decision checks

`lfx.base.models.decisions.checks` asks a decision model several yes/no questions about one text. Each question is a _check_, such as "Does this message contain personal information?". A Yes answer means the text violates the check.

Use `evaluate_independent_checks()` when every check needs its own verdict. One Choice request over the checks would make the model spread a single probability distribution across them, so the checks would compete with each other. Separate Boolean decisions keep each verdict independent.

The module has no component of its own. Guardrails is the first planned consumer.

## How a run works

1. Every question is validated first. A blank question raises `DecisionConfigurationError` before any request is sent, so it costs nothing.
1. Each check goes to the provider as its own Boolean decision, one after another, through `evaluate_decision()`. That function applies the same model provider policy, switched-off check, and credential lookup as the Decision Model component. It uses only the provider's own key, never a key from the flow.
1. No Yes or No descriptions are sent. OpenAI rejects them, and OpenRouter requires both, so a request without them works with TypeSafe, Perplexity, OpenAI, and OpenRouter.
1. The function returns a `CheckRun` that holds one `CheckOutcome` per check, in the order asked.

## Outcomes

| `status` | When | `violation_probability` | `result` | `error` |
| --- | --- | --- | --- | --- |
| `answered` | The provider answered. | The provider's `probability_true` | The provider's evidence | `None` |
| `refused` | The provider declined to answer. OpenAI and OpenRouter document refusals. | `None` | The refusal evidence | `None` |
| `failed` | The request failed, or the answer was unusable. | `None` | `None` | `category` and `message` |
| `not_requested` | A stop rule or a stopping error ended the run first. | `None` | `None` | `None` |

The outcome model rejects any other combination. For example, a check that wasn't answered can't carry a probability of `0`.

## Probability of violation

- The violation probability of a check is the provider's `probability_true` for its question.
- The provider's `confidence` stays in `result` as evidence. It never changes the probability.
- A missing value stays `None`. A failure, refusal, or unasked check is never read as a low probability.
- A result that doesn't answer the Boolean question it was sent for fails the check with `invalid_response`.

## Failures and stopping

A `failed` outcome carries the error category from `DecisionEvaluationError`:

- `timeout`
- `transport`
- `http_error`
- `input_too_large`
- `invalid_response`

Messages never quote provider or user content.

Pass `stop_on`, a predicate that takes the check name and its outcome, to end a run early. Once it returns `True`, every later check is `not_requested` and is never sent. Two predicates a caller might use:

- Stop at the first `failed` or `refused` check, when one incomplete check already decides the result.
- Stop at the first check answered at or above a threshold, when one violation already decides the result.

A configuration error (`DecisionConfigurationError`) or a permission error (`PermissionError`, which includes a model provider policy denial) always stops the run and is raised, because the next request would use the same model and key. To keep what a stopped run did, pass an empty `outcomes` dict. Before the error is raised, the stopping check is recorded as `failed` with the category `configuration_error` or `permission_denied`, and every later check as `not_requested`. `CheckRun(outcomes=outcomes).usage` then still counts the tokens of the earlier checks that were answered or refused.

## Grouping

Every check is its own request for every provider. `CheckRun.grouping` records this as `one_request_per_category`, so a result can show it.

`_INDEPENDENT_BATCH_PROVIDERS` lists the providers that may answer several checks in one request. It is empty. Perplexity must never be added, because its full model answers grouped questions jointly, so an answer can change with its group. A provider can be added only after multi-question requests exist and a live check shows that its grouped answers match its single-question answers.

## Token usage

`CheckRun.usage` sums each token count across the checks that were answered or refused. Refusals count because a refusal is billed too. A `failed` check adds nothing, even when the provider billed the request and reported usage, because the answer is discarded with its usage. A count that no kept answer reported stays `None`. The run doesn't use `accumulate_usage`, which keeps the largest value per field. That fits the chunks of one streamed reply, but it would undercount several separate requests.

## Concurrency

Checks run one after another. Per-request keys live in context variables, so a later parallel version must copy the context into each worker.

## Tests

`src/lfx/tests/unit/base/models/test_decision_checks.py` runs the real adapters for all four providers, with only `provider_safe_httpx_post` replaced. It makes no paid requests.

```bash
cd src/lfx
uv run pytest tests/unit/base/models/test_decision_checks.py
```
