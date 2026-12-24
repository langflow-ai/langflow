import type { DecisionFormatters } from "./decision-outcome";
import {
  type GuardrailCheck,
  type GuardrailsEvidence,
  isIncomplete,
} from "./guardrails-evidence";

/**
 * How a Guardrails run and each of its checks ended, as statements built only
 * from what the backend recorded. The panel renders these; it decides nothing.
 */

export type GuardrailsVerdict = "passed" | "blocked" | "stopped";

export type GuardrailCheckResult =
  | "blocked"
  | "flagged"
  | "passed"
  | "failed"
  | "refused"
  | "notChecked";

/** Who produced a category's evidence, as Sean's spec labels it. */
export type GuardrailEvidenceSource = "model" | "rule" | "ruleAndModel";

export interface TranslatedText {
  key: string;
  params: Record<string, string | number>;
}

export interface GuardrailsOutcome {
  verdict: GuardrailsVerdict;
  reason: TranslatedText;
  /** Checks that failed or were refused; `null` when every asked check answered. */
  incomplete: { count: number } | null;
}

/** The rules' backend message when the run stopped them from answering. */
export const RULES_DECISIVE_NOTE = "skipped (rules decisive)";

const sortByRisk = (checks: GuardrailCheck[]) =>
  [...checks].sort(
    (a, b) =>
      (b.violationProbability ?? b.rule?.score ?? 0) -
      (a.violationProbability ?? a.rule?.score ?? 0),
  );

const reachesBlock = (check: GuardrailCheck, block: number | null): boolean => {
  if (block === null) return false;
  const score = Math.max(
    check.violationProbability ?? -1,
    check.rule?.score ?? -1,
  );
  return score >= block;
};

const ruleOutweighsModel = (check: GuardrailCheck): boolean =>
  check.rule !== null &&
  check.rule.source !== "decision" &&
  check.violationProbability !== null &&
  check.rule.score !== null &&
  check.rule.score > check.violationProbability;

export function checkResultOf(
  check: GuardrailCheck,
  evidence: GuardrailsEvidence,
): GuardrailCheckResult {
  if (check.status === "failed") return "failed";
  if (check.status === "refused") return "refused";
  const blocks = reachesBlock(check, evidence.blockThreshold);
  // Rules + AI names its violations; AI checks has no list, so the block
  // threshold alone decides.
  if (check.violation) return blocks ? "blocked" : "flagged";
  if (check.flagged) return "flagged";
  if (evidence.method === "ai_checks" && blocks) return "blocked";
  if (check.status === "answered" || check.rule !== null) return "passed";
  return "notChecked";
}

export function evidenceSourceOf(
  check: GuardrailCheck,
): GuardrailEvidenceSource | null {
  const source = check.rule?.source;
  if (source === "heuristic") return "rule";
  if (source === "heuristic+decision") return "ruleAndModel";
  if (source === "decision" || check.status === "answered") return "model";
  return null;
}

function failReason(
  evidence: GuardrailsEvidence,
  format: DecisionFormatters,
): TranslatedText {
  if (evidence.sanitizationError) {
    return { key: "guardrails.reason.sanitizeRefused", params: {} };
  }
  const threshold =
    evidence.blockThreshold === null
      ? ""
      : format.percent(evidence.blockThreshold);
  const [top] = sortByRisk(
    evidence.checks.filter((check) => {
      const result = checkResultOf(check, evidence);
      return result === "blocked" || result === "flagged";
    }),
  );
  if (top) {
    const result = checkResultOf(top, evidence);
    if (top.violationProbability === null) {
      const key =
        evidence.note === RULES_DECISIVE_NOTE
          ? "guardrails.reason.ruleDecided"
          : "guardrails.reason.ruleMatched";
      return { key, params: { category: top.category } };
    }
    // The rule carried the finding: naming the model's lower probability as
    // the cause would say it crossed a line it never reached.
    if (ruleOutweighsModel(top)) {
      return {
        key: "guardrails.reason.ruleKept",
        params: {
          category: top.category,
          probability: format.percent(top.violationProbability),
        },
      };
    }
    if (result === "flagged") {
      return {
        key: "guardrails.reason.flagged",
        params: { category: top.category },
      };
    }
    return {
      key: "guardrails.reason.blocked",
      params: {
        category: top.category,
        probability: format.percent(top.violationProbability),
        threshold,
      },
    };
  }
  if (isIncomplete(evidence)) {
    return { key: "guardrails.reason.incomplete", params: {} };
  }
  // AI checks' jailbreak and prompt injection heuristic fails the text
  // before any question is sent.
  if (evidence.checks.every((check) => check.status === "not_requested")) {
    return { key: "guardrails.reason.blockedBeforeModel", params: {} };
  }
  return { key: "guardrails.reason.failed", params: {} };
}

function passReason(
  evidence: GuardrailsEvidence,
  format: DecisionFormatters,
): TranslatedText {
  const answered = evidence.checks.filter(
    (check) => check.status === "answered",
  ).length;
  if (answered === 0 || evidence.blockThreshold === null) {
    return { key: "guardrails.reason.passedNoModel", params: {} };
  }
  return {
    key: isIncomplete(evidence)
      ? "guardrails.reason.passedAnswered"
      : "guardrails.reason.passed",
    params: {
      count: answered,
      threshold: format.percent(evidence.blockThreshold),
    },
  };
}

export function describeGuardrailsOutcome(
  evidence: GuardrailsEvidence,
  format: DecisionFormatters,
): GuardrailsOutcome {
  const unanswered = evidence.checks.filter(
    (check) => check.status === "failed" || check.status === "refused",
  ).length;
  const incomplete = unanswered > 0 ? { count: unanswered } : null;
  if (evidence.result === null) {
    return {
      verdict: "stopped",
      reason: { key: "guardrails.reason.stopped", params: {} },
      incomplete,
    };
  }
  if (evidence.result === "pass") {
    return {
      verdict: "passed",
      reason: passReason(evidence, format),
      incomplete,
    };
  }
  return {
    verdict: "blocked",
    reason: failReason(evidence, format),
    incomplete,
  };
}
