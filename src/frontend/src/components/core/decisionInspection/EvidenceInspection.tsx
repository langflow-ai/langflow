import {
  type DecisionEvidence,
  findDecisionEvidence,
} from "./decision-evidence";
import GuardrailsInspection from "./GuardrailsInspection";
import {
  findGuardrailsEvidence,
  type GuardrailsEvidence,
} from "./guardrails-evidence";
import DecisionInspection from "./index";

export type InspectionEvidence =
  | { kind: "guardrails"; evidence: GuardrailsEvidence }
  | { kind: "decision"; evidence: DecisionEvidence };

/**
 * The evidence a result or log carries, searched in the order given so a
 * component's output wins over the log it also wrote. The two shapes never
 * overlap: a Guardrails category has no `kind` or `request`.
 */
export function findInspectionEvidence(
  ...sources: unknown[]
): InspectionEvidence | null {
  for (const source of sources) {
    const guardrails = findGuardrailsEvidence(source);
    if (guardrails) return { kind: "guardrails", evidence: guardrails };
    const decision = findDecisionEvidence(source);
    if (decision) return { kind: "decision", evidence: decision };
  }
  return null;
}

/**
 * The evidence for one inspected output. The logs are searched after the
 * output, because a run that stopped has no output but keeps its log. A
 * Guardrails log on a finished run only repeats its Result Data, and read
 * alone it would look like a stopped run, so it is shown only when the build
 * failed.
 */
export function findOutputInspection(
  output: unknown,
  logs: unknown,
  buildFailed: boolean,
): InspectionEvidence | null {
  const found = findInspectionEvidence(output, logs);
  if (
    found?.kind === "guardrails" &&
    found.evidence.result === null &&
    !buildFailed
  ) {
    return null;
  }
  return found;
}

interface EvidenceInspectionProps {
  inspection: InspectionEvidence;
  className?: string;
}

/** The read-only panel for whichever evidence was found. */
export function EvidenceInspection({
  inspection,
  className,
}: EvidenceInspectionProps) {
  return inspection.kind === "guardrails" ? (
    <GuardrailsInspection
      evidence={inspection.evidence}
      className={className}
    />
  ) : (
    <DecisionInspection evidence={inspection.evidence} className={className} />
  );
}

export default EvidenceInspection;
