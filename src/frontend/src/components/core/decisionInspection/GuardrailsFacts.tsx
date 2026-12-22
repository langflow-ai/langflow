import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { DecisionFormatters } from "./decision-outcome";
import type {
  GuardrailsCheckingMethod,
  GuardrailsEvidence,
} from "./guardrails-evidence";
import { RULES_DECISIVE_NOTE } from "./guardrails-outcome";

// The Checking Method options as the node shows them; component options aren't translated.
const METHOD_LABEL: Record<GuardrailsCheckingMethod, string> = {
  ai_checks: "AI checks",
  rules_and_ai: "Rules + AI",
};

function Fact({
  label,
  testId,
  children,
}: {
  label: string;
  testId: string;
  children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="break-words text-sm" data-testid={testId}>
        {children}
      </dd>
    </div>
  );
}

interface GuardrailsFactsProps {
  evidence: GuardrailsEvidence;
  format: DecisionFormatters;
}

/** Who answered, the lines the run applied, and what it cost. */
export function GuardrailsFacts({ evidence, format }: GuardrailsFactsProps) {
  const { t } = useTranslation();
  const missing = t("decision.notReported");
  const asked = evidence.checks.filter(
    (check) => check.status !== null && check.status !== "not_requested",
  ).length;
  const answered = evidence.checks.filter(
    (check) => check.status === "answered",
  ).length;
  const tokens = evidence.usage?.totalTokens ?? null;
  // A failure's reason shows on its row; only a note no row carries goes here.
  const note =
    evidence.note &&
    evidence.note !== RULES_DECISIVE_NOTE &&
    !evidence.checks.some((check) => check.error || check.refusal)
      ? evidence.note
      : null;

  return (
    <dl
      className="grid grid-cols-1 gap-3 border-t border-border pt-3 sm:grid-cols-2"
      data-testid="guardrails-facts"
    >
      <Fact label={t("decision.model")} testId="guardrails-model">
        {evidence.provider && evidence.model
          ? t("decision.providerModel", {
              provider: evidence.provider,
              model: evidence.model,
            })
          : missing}
      </Fact>
      <Fact label={t("guardrails.checkingMethod")} testId="guardrails-method">
        {evidence.method ? METHOD_LABEL[evidence.method] : missing}
      </Fact>
      <Fact label={t("guardrails.blockAt")} testId="guardrails-block-at">
        {evidence.blockThreshold === null
          ? missing
          : format.percent(evidence.blockThreshold)}
      </Fact>
      <Fact label={t("guardrails.reviewAt")} testId="guardrails-review-at">
        {evidence.method === "ai_checks"
          ? t("guardrails.noReviewStage")
          : evidence.reviewThreshold === null
            ? missing
            : format.percent(evidence.reviewThreshold)}
      </Fact>
      <Fact label={t("guardrails.requests")} testId="guardrails-requests">
        {asked === 0
          ? t("guardrails.requestsNone")
          : tokens === null
            ? t("guardrails.requestsAnswered", { answered, asked })
            : t("guardrails.requestsWithTokens", {
                answered,
                asked,
                tokens: format.number(tokens),
              })}
      </Fact>
      {note && (
        <Fact label={t("guardrails.note")} testId="guardrails-note">
          {note}
        </Fact>
      )}
    </dl>
  );
}

export default GuardrailsFacts;
