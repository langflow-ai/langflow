# Decision acceptance policy

A decision model returns a probability for each outcome. A consumer, such as the Smart Router, must then decide whether the most likely outcome is sure enough to act on. The module `lfx.base.models.decisions.policy` holds that rule so that every consumer applies it the same way.

This note describes the shared rule. It is not a user guide. For the Smart Router's user-facing behavior, see `docs/docs/Components/smart-router.mdx`.

## What the module provides

| Name | Purpose |
|---|---|
| `validate_probability(value, name="Minimum Probability")` | Returns a minimum probability as a float from 0 to 1. Raises `DecisionConfigurationError` with a message that names the field. |
| `accept_top_outcome(probabilities, thresholds)` | Returns an `Acceptance` verdict for the single most likely outcome. |
| `Acceptance` | A frozen record with `reason`, `top_probability`, `top_outcome`, `applied_threshold`, and `winner`. The `accepted` property is true only when `reason` is `accepted`. |

## Validate a minimum probability

`validate_probability` accepts an integer or float from 0 to 1, or text that holds such a number, because a table cell can store a number as text.

It rejects these values with `DecisionConfigurationError`:

- A blank value: `None`, an empty string, or only spaces. The message asks the builder to enter a value, for example "Enter a Minimum Probability from 0 to 1, such as 0.7." A blank threshold never means 0, because 0 would accept every answer.
- A Boolean, text that is not a number, NaN, infinity, or a number outside 0 to 1. The message says that the field must be a number from 0 to 1.

`DecisionConfigurationError` is a `ValueError`. Consumers treat it as a hard failure that stops the run, even when they have a fallback for uncertain answers.

## Accept the top outcome

`accept_top_outcome` takes the provider's probabilities and a minimum probability for each outcome. It returns one of three reasons:

| Reason | When | `top_outcome` and `applied_threshold` | `winner` |
|---|---|---|---|
| `accepted` | One outcome has the highest probability, and that probability is at or above its own threshold. | Set | The top outcome |
| `below_minimum_probability` | One outcome has the highest probability, but that probability is below its own threshold. | Set | `None` |
| `tied_top_probability` | Two or more outcomes share the highest probability. | `None` | `None` |

The rule has these properties:

- Only the top outcome can win. A runner-up that meets its own lower threshold is never accepted in place of an unsure top outcome.
- Each outcome uses its own threshold. A consumer that has one threshold for every outcome passes the same value for each.
- A tie at the top is always unsure, whatever the thresholds are. The order in which a provider lists outcomes never picks the winner.
- An empty distribution raises `ValueError`. Provider adapters reject such a response before it reaches a consumer, so this indicates a programming error.

`accept_top_outcome` expects a result that the provider adapter has already validated for the request: every requested outcome has a probability, and no other outcome does. The thresholds must cover every outcome in the distribution.

## Consumers

The Smart Router uses both helpers in Decision Model mode for the Choice and Boolean decision types. Its decision evidence is unchanged: the committed fixtures in `src/backend/tests/unit/components/llm_operations/decision_evidence_fixtures.json` regenerate with no difference.

The consumer decides what an unsure verdict does. For example, the Smart Router always routes an unsure answer to its Else output. Its Evaluation Error Action setting applies only to evaluation errors and refusals. Score decisions round the probability-weighted score to a level and don't use this rule.

## Tests

- `src/lfx/tests/unit/base/models/test_decision_policy.py` covers the helpers directly.
- `src/backend/tests/unit/components/llm_operations/test_llm_conditional_router.py` and `test_decision_evidence_fixtures.py` cover the Smart Router's use of them.
