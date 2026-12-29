import { useTranslation } from "react-i18next";
import type { DecisionFormatters } from "./decision-outcome";
import type { GuardrailCheck } from "./guardrails-evidence";

/** What the model was asked and what it reported, kept out of the row itself. */
export function GuardrailsCheckDetails({
  check,
  format,
}: {
  check: GuardrailCheck;
  format: DecisionFormatters;
}) {
  const { t } = useTranslation();
  const reason = check.error?.message || check.refusal;
  if (!check.question && !reason && !check.requestId) return null;
  return (
    <details className="mt-1 text-xs text-muted-foreground">
      <summary className="cursor-pointer select-none rounded-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring">
        {t("guardrails.details")}
      </summary>
      <dl className="mt-1 flex flex-col gap-1">
        {reason && (
          <div>
            <dt className="font-medium text-foreground">
              {t("guardrails.reasonLabel")}
            </dt>
            <dd className="whitespace-pre-wrap break-words">{reason}</dd>
          </div>
        )}
        {check.question && (
          <div>
            <dt className="font-medium text-foreground">
              {t("decision.question")}
            </dt>
            <dd className="break-words">{check.question}</dd>
          </div>
        )}
        {check.status === "answered" && (
          <div>
            <dt className="font-medium text-foreground">
              {t("decision.confidence")}
            </dt>
            <dd>
              {check.confidence === null
                ? t("decision.notReported")
                : format.percent(check.confidence)}
            </dd>
          </div>
        )}
        {check.requestId && (
          <div>
            <dt className="font-medium text-foreground">
              {t("decision.requestId")}
            </dt>
            <dd className="font-mono">{check.requestId}</dd>
          </div>
        )}
      </dl>
    </details>
  );
}

export default GuardrailsCheckDetails;
