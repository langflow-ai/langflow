import { useId } from "react";
import { useTranslation } from "react-i18next";
import {
  Table,
  TableBody,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { cn } from "@/utils/utils";
import GuardrailsCheckRow from "./GuardrailsCheckRow";
import GuardrailsFacts from "./GuardrailsFacts";
import GuardrailsSummary from "./GuardrailsSummary";
import type { GuardrailsEvidence } from "./guardrails-evidence";
import { describeGuardrailsOutcome } from "./guardrails-outcome";
import { useDecisionFormatters } from "./use-decision-formatters";

interface GuardrailsInspectionProps {
  evidence: GuardrailsEvidence;
  className?: string;
}

/**
 * Read-only view of a Guardrails run on a decision model: each category is its
 * own check, so several can fail at once. Built from the recorded evidence; it
 * never runs anything.
 */
export function GuardrailsInspection({
  evidence,
  className,
}: GuardrailsInspectionProps) {
  const { t } = useTranslation();
  const format = useDecisionFormatters();
  const titleId = useId();
  const outcome = describeGuardrailsOutcome(evidence, format);
  const showLines = evidence.checks.some(
    (check) => check.violationProbability !== null,
  );

  return (
    <section
      aria-labelledby={titleId}
      className={cn(
        "flex flex-col gap-4 rounded-md border border-border bg-background p-4",
        className,
      )}
      data-testid="guardrails-inspection"
    >
      <h4 id={titleId} className="text-sm font-semibold">
        {t("guardrails.title")}
      </h4>
      <GuardrailsSummary evidence={evidence} outcome={outcome} />
      <Table data-testid="guardrails-checks">
        <caption className="sr-only">{t("guardrails.caption")}</caption>
        <TableHeader>
          <TableRow>
            <TableHead>{t("guardrails.category")}</TableHead>
            {/* Fixed widths keep an opened row's details from squeezing these. */}
            <TableHead className="w-44">{t("guardrails.evidence")}</TableHead>
            <TableHead className="w-40">
              {t("guardrails.result.title")}
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {evidence.checks.map((check) => (
            <GuardrailsCheckRow
              key={check.category}
              check={check}
              evidence={evidence}
              format={format}
            />
          ))}
        </TableBody>
      </Table>
      {showLines && (
        <ul
          className="flex flex-wrap gap-4 text-xs text-muted-foreground"
          data-testid="guardrails-legend"
        >
          {evidence.blockThreshold !== null && (
            <li className="flex items-center gap-1.5">
              <span className="h-3 w-0.5 bg-foreground" aria-hidden="true" />
              {t("guardrails.legend.block", {
                threshold: format.percent(evidence.blockThreshold),
              })}
            </li>
          )}
          {evidence.reviewThreshold !== null && (
            <li className="flex items-center gap-1.5">
              <span className="h-3 w-0.5 bg-status-yellow" aria-hidden="true" />
              {t("guardrails.legend.review", {
                threshold: format.percent(evidence.reviewThreshold),
              })}
            </li>
          )}
        </ul>
      )}
      <GuardrailsFacts evidence={evidence} format={format} />
    </section>
  );
}

export default GuardrailsInspection;
