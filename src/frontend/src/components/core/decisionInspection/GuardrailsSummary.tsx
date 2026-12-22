import { useTranslation } from "react-i18next";
import { Badge, type BadgeProps } from "@/components/ui/badge";
import type { GuardrailsEvidence } from "./guardrails-evidence";
import type {
  GuardrailsOutcome,
  GuardrailsVerdict,
} from "./guardrails-outcome";

const VERDICT_VARIANT: Record<GuardrailsVerdict, BadgeProps["variant"]> = {
  passed: "successStatic",
  blocked: "errorStatic",
  stopped: "errorStatic",
};

// The node's output names, which aren't translated.
const OUTPUT_LABEL = { pass: "Pass", fail: "Fail" } as const;

interface GuardrailsSummaryProps {
  evidence: GuardrailsEvidence;
  outcome: GuardrailsOutcome;
}

/**
 * The run at a glance. An unanswered check gets its own amber notice next to
 * the verdict, so a pass with missing checks never reads as all-clear.
 */
export function GuardrailsSummary({
  evidence,
  outcome,
}: GuardrailsSummaryProps) {
  const { t } = useTranslation();
  const { incomplete } = outcome;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Badge
          variant={VERDICT_VARIANT[outcome.verdict]}
          size="sq"
          data-testid="guardrails-verdict"
        >
          {t(`guardrails.verdict.${outcome.verdict}`)}
        </Badge>
        {evidence.result && (
          <p className="text-sm" data-testid="guardrails-output">
            <span className="text-muted-foreground">
              {t("guardrails.output")}
            </span>{" "}
            <span className="font-medium">{OUTPUT_LABEL[evidence.result]}</span>
          </p>
        )}
      </div>
      <p className="text-sm" data-testid="guardrails-reason">
        {t(outcome.reason.key, outcome.reason.params)}
      </p>
      {incomplete && (
        <div
          role="status"
          className="rounded-md border border-accent-amber-foreground/40 bg-accent-amber-foreground/5 p-3 text-accent-amber-foreground dark:bg-accent-amber-foreground/10"
          data-testid="guardrails-incomplete"
        >
          <p className="text-sm font-medium">
            {t("guardrails.incomplete.title")}
          </p>
          <p className="mt-1 text-sm">
            {t(`guardrails.incomplete.${outcome.verdict}`, {
              count: incomplete.count,
            })}
          </p>
        </div>
      )}
      {evidence.sanitizationError && (
        <div
          className="rounded-md border border-border bg-muted p-3"
          data-testid="guardrails-sanitize-refused"
        >
          <p className="text-sm font-medium">
            {t("guardrails.sanitizeRefused")}
          </p>
          <p className="mt-1 whitespace-pre-wrap break-words text-sm text-muted-foreground">
            {evidence.sanitizationError}
          </p>
        </div>
      )}
    </div>
  );
}

export default GuardrailsSummary;
