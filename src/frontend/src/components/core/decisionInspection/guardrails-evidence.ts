/**
 * Reads the decision evidence the Guardrails component records when its
 * semantic checks run on a decision model, without reinterpreting it.
 *
 * Each enabled category is its own yes/no question, so several can fail at
 * once and none excludes another. Two places carry the evidence:
 *
 * - the Result Data, with `model_evaluator: "decision_model"` and
 *   `decision_evaluation`;
 * - the "Guardrails decision evidence" log, which has the shape of
 *   `decision_evaluation` alone and is kept when the run stops with an error.
 *
 * A probability is only ever the provider's answer. A rule score is never
 * presented as one, and a category that was not answered has no probability.
 */

import {
  type DecisionFailure,
  failureOf,
  findFirstEvidence,
  finite,
  isRecord,
  probability,
  text,
  type UnknownRecord,
} from "./evidence-values";

/** The log entry Guardrails writes, also kept when the run stops. */
export const GUARDRAILS_DECISION_EVIDENCE_LOG = "Guardrails decision evidence";

export type GuardrailsCheckingMethod = "ai_checks" | "rules_and_ai";

export type GuardrailCheckStatus =
  | "answered"
  | "refused"
  | "failed"
  | "not_requested";

/** Who set a category's score in Rules + AI, as the backend labels it. */
export type GuardrailScoreSource =
  | "heuristic"
  | "decision"
  | "heuristic+decision";

export interface GuardrailRuleResult {
  /** The merged score: the rule's, or the model's when it was higher. */
  score: number | null;
  source: GuardrailScoreSource | null;
  /** Pattern name → match count, such as `{ EMAIL: 1 }`. */
  matches: Record<string, number>;
}

export interface GuardrailCheck {
  category: string;
  /** `null` when the category was never part of the decision run. */
  status: GuardrailCheckStatus | null;
  question: string | null;
  violationProbability: number | null;
  confidence: number | null;
  model: string | null;
  /** False when the provider did not name the model and the request's is shown. */
  modelReported: boolean;
  requestId: string | null;
  refusal: string | null;
  error: DecisionFailure | null;
  /** Present in Rules + AI only; AI checks has no rule stage. */
  rule: GuardrailRuleResult | null;
  /** Listed as a violation by the backend. */
  violation: boolean;
  /** Reached the review threshold and was handed to Action for Flagged Text. */
  flagged: boolean;
  /** Not answered, but the run went on (Block When a Check Fails to Run off). */
  unverified: boolean;
}

export interface GuardrailsUsage {
  inputTokens: number | null;
  outputTokens: number | null;
  totalTokens: number | null;
}

export interface GuardrailsEvidence {
  /** `null` when only the log is available and the method can't be told. */
  method: GuardrailsCheckingMethod | null;
  provider: string | null;
  model: string | null;
  /** `null` when the run stopped before returning a result. */
  result: "pass" | "fail" | null;
  /** Rules + AI's action: `pass`, `block` or `sanitize`. */
  action: string | null;
  blockThreshold: number | null;
  /** `null` in AI checks, which has no review stage. */
  reviewThreshold: number | null;
  checks: GuardrailCheck[];
  /** The first failure, refusal, or reason no request was sent. */
  note: string | null;
  justification: string | null;
  sanitizationError: string | null;
  usage: GuardrailsUsage | null;
}

const STATUSES: readonly GuardrailCheckStatus[] = [
  "answered",
  "refused",
  "failed",
  "not_requested",
];
const SOURCES: readonly GuardrailScoreSource[] = [
  "heuristic",
  "decision",
  "heuristic+decision",
];

const oneOf = <T extends string>(
  value: unknown,
  allowed: readonly T[],
): T | null => (allowed.includes(value as T) ? (value as T) : null);

const strings = (value: unknown): string[] =>
  Array.isArray(value)
    ? value.filter((item): item is string => text(item) !== null)
    : [];

// The backend reports a rule's matches three ways: PII-style rules count each
// pattern, the jailbreak, prompt injection and URL rules list their hits, and
// Scope sets a flag. The panel shows the name only; a listed hit is mostly the
// rule's own regular expression, which says nothing to the reader.
function counts(value: unknown): Record<string, number> {
  if (!isRecord(value)) return {};
  return Object.fromEntries(
    Object.entries(value).flatMap(([name, raw]) => {
      const count = Array.isArray(raw)
        ? raw.length
        : raw === true
          ? 1
          : finite(raw);
      return count === null || count <= 0 ? [] : [[name, count] as const];
    }),
  );
}

// The decision run's own shape; a category entry never has `kind` or
// `request`, so the Decision panel's parser never claims one.
const isGuardrailsEvaluation = (value: UnknownRecord): boolean =>
  value.grouping === "one_request_per_category" &&
  value.mapping === "violation_probability" &&
  isRecord(value.categories);

const isGuardrailsResult = (value: UnknownRecord): boolean =>
  value.model_evaluator === "decision_model" &&
  isRecord(value.decision_evaluation) &&
  isGuardrailsEvaluation(value.decision_evaluation);

function ruleOf(value: unknown): GuardrailRuleResult | null {
  if (!isRecord(value)) return null;
  return {
    score: probability(value.score),
    source: oneOf(value.source, SOURCES),
    matches: counts(value.matches),
  };
}

interface CategoryLists {
  violations: ReadonlySet<string>;
  flagged: ReadonlySet<string>;
  unverified: ReadonlySet<string>;
}

function checkOf(
  category: string,
  answer: UnknownRecord | null,
  rule: GuardrailRuleResult | null,
  lists: CategoryLists,
): GuardrailCheck {
  const status = oneOf(answer?.status, STATUSES);
  return {
    category,
    status,
    question: text(answer?.question),
    // Only an answered category has a probability, whatever else was sent.
    violationProbability:
      status === "answered" ? probability(answer?.violation_probability) : null,
    confidence: probability(answer?.confidence),
    model: text(answer?.model),
    modelReported: answer?.model_source !== "request",
    requestId: text(answer?.request_id),
    refusal: text(answer?.refusal),
    error: status === "failed" ? failureOf(answer?.error) : null,
    rule,
    violation: lists.violations.has(category),
    flagged: lists.flagged.has(category),
    unverified: lists.unverified.has(category),
  };
}

function usageOf(value: unknown): GuardrailsUsage | null {
  if (!isRecord(value)) return null;
  return {
    inputTokens: finite(value.input_tokens),
    outputTokens: finite(value.output_tokens),
    totalTokens: finite(value.total_tokens),
  };
}

function fromEvaluation(
  evaluation: UnknownRecord,
  result: UnknownRecord | null,
): GuardrailsEvidence {
  const categories = evaluation.categories as UnknownRecord;
  const thresholds = isRecord(evaluation.threshold_basis)
    ? evaluation.threshold_basis
    : {};
  const detail = isRecord(result?.detail) ? result.detail : null;
  const lists: CategoryLists = {
    violations: new Set(strings(result?.violations)),
    flagged: new Set(strings(result?.flagged)),
    unverified: new Set(strings(result?.unverified_categories)),
  };

  // Asked categories in the backend's order, then any category only the
  // rules scored, such as one skipped because the rules already decided.
  const names = [
    ...Object.keys(categories),
    ...Object.keys(detail ?? {}).filter((name) => !(name in categories)),
  ];
  const checks = names.map((name) =>
    checkOf(
      name,
      isRecord(categories[name]) ? categories[name] : null,
      detail ? ruleOf(detail[name]) : null,
      lists,
    ),
  );

  const resultValue = result?.result;
  let method: GuardrailsCheckingMethod | null = null;
  if (result) method = detail ? "rules_and_ai" : "ai_checks";
  else if ("review" in thresholds)
    method = thresholds.review === null ? "ai_checks" : "rules_and_ai";

  return {
    method,
    provider: text(evaluation.provider),
    model: text(evaluation.model),
    result:
      resultValue === "pass" || resultValue === "fail" ? resultValue : null,
    action: text(result?.action),
    blockThreshold: probability(thresholds.block),
    reviewThreshold: probability(thresholds.review),
    checks,
    note: text(result?.llm_error),
    justification: text(result?.justification),
    sanitizationError: text(result?.sanitization_error),
    usage: usageOf(evaluation.usage),
  };
}

function parse(value: UnknownRecord): GuardrailsEvidence | null {
  if (isGuardrailsResult(value))
    return fromEvaluation(value.decision_evaluation as UnknownRecord, value);
  if (isGuardrailsEvaluation(value)) return fromEvaluation(value, null);
  return null;
}

/**
 * The first Guardrails decision evidence in a component result, log list or
 * trace span output. A result wins over the log it also wrote.
 */
export function findGuardrailsEvidence(
  value: unknown,
): GuardrailsEvidence | null {
  return findFirstEvidence(value, parse);
}

/**
 * True when at least one check was not answered because it failed or was
 * refused. Such a run is never an all-clear, even when its result is pass.
 */
export const isIncomplete = (evidence: GuardrailsEvidence): boolean =>
  evidence.checks.some(
    (check) => check.status === "failed" || check.status === "refused",
  );
