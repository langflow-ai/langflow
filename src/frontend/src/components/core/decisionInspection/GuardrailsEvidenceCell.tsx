import { useTranslation } from "react-i18next";
import { cn } from "@/utils/utils";
import type { DecisionFormatters } from "./decision-outcome";
import type { GuardrailCheck } from "./guardrails-evidence";
import {
  evidenceSourceOf,
  type GuardrailCheckResult,
} from "./guardrails-outcome";

// Fixed status hues, the same in both themes; the number beside each bar
// carries the value, so color is never the only signal.
const FILL: Partial<Record<GuardrailCheckResult, string>> = {
  blocked: "bg-status-red",
  flagged: "bg-status-yellow",
  passed: "bg-status-green",
};

interface GuardrailsEvidenceCellProps {
  check: GuardrailCheck;
  result: GuardrailCheckResult;
  blockThreshold: number | null;
  reviewThreshold: number | null;
  format: DecisionFormatters;
}

function Tick({ at, className }: { at: number; className: string }) {
  return (
    <span
      className={cn("absolute -top-1 h-3.5 w-0.5", className)}
      style={{ left: `${at * 100}%` }}
    />
  );
}

/**
 * The model's probability as a bar with the block and review lines, then who
 * produced the evidence and any rule pattern that matched. A rule score is
 * never drawn as a probability: a rule-only finding shows its pattern alone.
 */
export function GuardrailsEvidenceCell({
  check,
  result,
  blockThreshold,
  reviewThreshold,
  format,
}: GuardrailsEvidenceCellProps) {
  const { t } = useTranslation();
  const probability = check.violationProbability;
  const source = evidenceSourceOf(check);
  const patterns = Object.keys(check.rule?.matches ?? {});

  return (
    <div className="flex flex-col gap-1">
      {probability !== null && (
        <div className="flex items-center gap-2">
          <div
            className="relative h-1.5 w-24 shrink-0 rounded-full bg-muted"
            aria-hidden="true"
          >
            <div
              className={cn(
                "h-full rounded-full",
                FILL[result] ?? "bg-primary",
              )}
              style={{ width: `${probability * 100}%` }}
            />
            {reviewThreshold !== null && (
              <Tick at={reviewThreshold} className="bg-status-yellow" />
            )}
            {blockThreshold !== null && (
              <Tick at={blockThreshold} className="bg-foreground" />
            )}
          </div>
          <span className="tabular-nums" data-testid="guardrails-probability">
            {format.percent(probability)}
          </span>
        </div>
      )}
      {source && (
        <span className="text-xs text-muted-foreground">
          {t(`guardrails.source.${source}`)}
        </span>
      )}
      {patterns.length > 0 && (
        <span className="text-xs text-muted-foreground">
          {/* Pattern names as the backend reports them, like component options. */}
          {t("guardrails.matched", { patterns: patterns.join(", ") })}
        </span>
      )}
      {probability === null && !source && patterns.length === 0 && (
        // Not asked, failed or refused: there is nothing to show, which is
        // not the same as a provider leaving a value out.
        <span className="text-muted-foreground">
          <span aria-hidden="true">—</span>
          <span className="sr-only">{t("guardrails.noEvidence")}</span>
        </span>
      )}
    </div>
  );
}

export default GuardrailsEvidenceCell;
