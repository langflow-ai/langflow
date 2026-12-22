import { useTranslation } from "react-i18next";
import { Badge, type BadgeProps } from "@/components/ui/badge";
import { TableCell, TableRow } from "@/components/ui/table";
import { testIdCase } from "@/utils/utils";
import type { DecisionFormatters } from "./decision-outcome";
import { KNOWN_FAILURE_CATEGORIES } from "./decision-outcome";
import GuardrailsCheckDetails from "./GuardrailsCheckDetails";
import GuardrailsEvidenceCell from "./GuardrailsEvidenceCell";
import type { GuardrailCheck, GuardrailsEvidence } from "./guardrails-evidence";
import { checkResultOf, type GuardrailCheckResult } from "./guardrails-outcome";

const RESULT_VARIANT: Record<GuardrailCheckResult, BadgeProps["variant"]> = {
  blocked: "errorStatic",
  flagged: "conflictContested",
  passed: "successStatic",
  failed: "conflictContested",
  refused: "conflictContested",
  notChecked: "secondaryStatic",
};

const isKnownFailure = (category: string) =>
  (KNOWN_FAILURE_CATEGORIES as readonly string[]).includes(category);

/** The status badge; a failure names its cause, as the backend reported it. */
function ResultCell({
  check,
  result,
}: {
  check: GuardrailCheck;
  result: GuardrailCheckResult;
}) {
  const { t } = useTranslation();
  const errorCategory = check.error?.category;
  let label = t(`guardrails.result.${result}`);
  let detail: string | null = null;
  if (result === "failed") {
    label =
      errorCategory && isKnownFailure(errorCategory)
        ? t(`decision.failure.${errorCategory}`)
        : (errorCategory ?? label);
    detail = t("guardrails.result.evaluationFailed");
  } else if (result === "refused") {
    label = t("decision.failure.refusal");
    detail = t("guardrails.result.scoreUnavailable");
  }
  return (
    <div className="flex flex-col items-start gap-1">
      <Badge
        variant={RESULT_VARIANT[result]}
        size="xq"
        className="whitespace-nowrap"
      >
        {label}
      </Badge>
      {detail && (
        <span className="text-xs text-muted-foreground">{detail}</span>
      )}
    </div>
  );
}

interface GuardrailsCheckRowProps {
  check: GuardrailCheck;
  evidence: GuardrailsEvidence;
  format: DecisionFormatters;
}

export function GuardrailsCheckRow({
  check,
  evidence,
  format,
}: GuardrailsCheckRowProps) {
  const result = checkResultOf(check, evidence);
  return (
    <TableRow data-testid={`guardrails-row-${testIdCase(check.category)}`}>
      <TableCell className="align-top font-medium">
        {check.category}
        <GuardrailsCheckDetails check={check} format={format} />
      </TableCell>
      <TableCell className="align-top">
        <GuardrailsEvidenceCell
          check={check}
          result={result}
          blockThreshold={evidence.blockThreshold}
          reviewThreshold={evidence.reviewThreshold}
          format={format}
        />
      </TableCell>
      <TableCell className="align-top">
        <ResultCell check={check} result={result} />
      </TableCell>
    </TableRow>
  );
}

export default GuardrailsCheckRow;
