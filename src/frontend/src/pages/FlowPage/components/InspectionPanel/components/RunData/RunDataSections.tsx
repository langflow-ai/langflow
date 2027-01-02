import { type ReactNode, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import StructuredValueTree from "@/components/core/structuredValueTree";
import { Button } from "@/components/ui/button";
import type {
  ComponentExecution,
  InspectedValue,
} from "@/controllers/API/queries/run-inspection";
import type { NodeDataType } from "@/types/flow";
import {
  annotationsUnder,
  fieldsNotRecorded,
  type NamedField,
  outputsNotProduced,
  parseJsonFields,
} from "./run-data-utils";

interface RunDataSectionsProps {
  execution: ComponentExecution;
  data: NodeDataType;
  /** Collections shallower than this start expanded. */
  defaultExpandDepth?: number;
  /** Prefix for test IDs, so the panel and the expanded view stay distinct. */
  testIdPrefix?: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function hasContent(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (Array.isArray(value)) return value.length > 0;
  if (isRecord(value)) return Object.keys(value).length > 0;
  return true;
}

function Section({
  title,
  testId,
  children,
}: {
  title: string;
  testId: string;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-2" data-testid={testId}>
      <h3 className="text-xs font-semibold text-foreground">{title}</h3>
      {children}
    </section>
  );
}

/** A collapsed list of field names, such as fields the run did not record. */
function FieldList({
  summary,
  fields,
  testId,
}: {
  summary: string;
  fields: NamedField[];
  testId: string;
}) {
  if (fields.length === 0) return null;
  return (
    <details className="text-xs text-muted-foreground" data-testid={testId}>
      <summary className="cursor-pointer select-none">
        {summary} ({fields.length})
      </summary>
      <ul className="mt-1 flex flex-col gap-0.5 pl-4">
        {fields.map((field) => (
          <li key={field.name} className="break-all">
            {field.displayName}
            {field.displayName !== field.name && (
              <span className="ml-1 font-mono text-[11px]">{field.name}</span>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}

/** The error text of a failed build, with its redaction or truncation note. */
function ErrorText({
  error,
  testId,
}: {
  error: InspectedValue;
  testId: string;
}) {
  const { t } = useTranslation();
  const atRoot = error.annotations.filter(
    (annotation) => annotation.path.length === 0,
  );
  const redacted = atRoot.some(({ kind }) => kind === "redacted");
  const truncation = atRoot.find(({ kind }) => kind === "truncated");
  const text = typeof error.value === "string" ? error.value : null;
  return (
    <div
      className="flex flex-col gap-1 rounded-md border border-destructive/40 bg-error-background p-3"
      data-testid={testId}
    >
      {(redacted || truncation) && (
        <span className="w-fit rounded border border-dashed border-muted-foreground px-1 text-[11px] font-medium text-foreground">
          {redacted
            ? t("structuredValue.redacted")
            : typeof truncation?.original_length === "number"
              ? t("structuredValue.truncatedCharacters", {
                  count: truncation.original_length,
                })
              : t("structuredValue.truncated")}
        </span>
      )}
      {!redacted && text !== null && (
        <pre className="whitespace-pre-wrap break-all font-mono text-xs text-error-foreground">
          {text}
        </pre>
      )}
    </div>
  );
}

/**
 * What one build of a component received and returned: its error, inputs,
 * outputs, and logs. Values render with the shared structured value tree, so
 * masked and shortened values carry the same notes as trigger payloads.
 */
export default function RunDataSections({
  execution,
  data,
  defaultExpandDepth = 1,
  testIdPrefix = "run-data",
}: RunDataSectionsProps) {
  const { t } = useTranslation();
  const [showRawText, setShowRawText] = useState(false);
  const template = data.node?.template;
  const declaredOutputs = data.node?.outputs;

  const inputs = useMemo(
    () => parseJsonFields(execution.inputs.value, execution.inputs.annotations),
    [execution.inputs],
  );
  const outputs = useMemo(
    () =>
      parseJsonFields(execution.outputs.value, execution.outputs.annotations),
    [execution.outputs],
  );
  const parsedAny = inputs.parsed.length > 0 || outputs.parsed.length > 0;
  const inputValue = showRawText ? execution.inputs.value : inputs.value;
  const inputAnnotations = showRawText
    ? execution.inputs.annotations
    : inputs.annotations;
  const outputValue = showRawText ? execution.outputs.value : outputs.value;
  const outputAnnotations = showRawText
    ? execution.outputs.annotations
    : outputs.annotations;
  // A masked error comes back as null with a note at its root, so a failed
  // build whose error text was withheld still shows the section.
  const hasError =
    execution.error.value != null ||
    execution.error.annotations.some(
      (annotation) => annotation.path.length === 0,
    );

  const notRecorded = useMemo(
    () => fieldsNotRecorded(template, execution.inputs.value),
    [template, execution.inputs.value],
  );
  const notProduced = useMemo(
    () =>
      execution.outputs_recorded
        ? outputsNotProduced(declaredOutputs, execution.outputs.value)
        : [],
    [declaredOutputs, execution.outputs_recorded, execution.outputs.value],
  );
  const outputLabels = useMemo(
    () =>
      new Map(
        (declaredOutputs ?? []).map((output) => [
          output.name,
          output.display_name || output.name,
        ]),
      ),
    [declaredOutputs],
  );
  const outputEntries = isRecord(outputValue)
    ? Object.entries(outputValue)
    : [];

  return (
    <div className="flex flex-col gap-4">
      {parsedAny && (
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span>{t("inspectionPanel.runData.parsedJsonNote")}</span>
          <Button
            variant="ghost"
            size="xs"
            aria-pressed={showRawText}
            onClick={() => setShowRawText((current) => !current)}
            data-testid={`${testIdPrefix}-raw-text-toggle`}
            ignoreTitleCase
          >
            {t("inspectionPanel.runData.showRawText")}
          </Button>
        </div>
      )}

      {hasError && (
        <Section
          title={t("inspectionPanel.runData.error")}
          testId={`${testIdPrefix}-error`}
        >
          <ErrorText
            error={execution.error}
            testId={`${testIdPrefix}-error-text`}
          />
        </Section>
      )}

      <Section
        title={t("inspectionPanel.runData.inputs")}
        testId={`${testIdPrefix}-inputs`}
      >
        <StructuredValueTree
          value={inputValue}
          rootLabel={t("inspectionPanel.runData.inputs")}
          annotations={inputAnnotations}
          defaultExpandDepth={defaultExpandDepth}
          testId={`${testIdPrefix}-inputs-tree`}
        />
        <FieldList
          summary={t("inspectionPanel.runData.notRecorded")}
          fields={notRecorded}
          testId={`${testIdPrefix}-not-recorded`}
        />
      </Section>

      <Section
        title={t("inspectionPanel.runData.outputs")}
        testId={`${testIdPrefix}-outputs`}
      >
        {!execution.outputs_recorded ? (
          <p
            className="text-xs text-muted-foreground"
            data-testid={`${testIdPrefix}-outputs-not-recorded`}
          >
            {t("inspectionPanel.runData.outputsNotRecorded")}
          </p>
        ) : outputEntries.length === 0 ? (
          <p
            className="text-xs text-muted-foreground"
            data-testid={`${testIdPrefix}-no-outputs`}
          >
            {t("inspectionPanel.runData.noOutputs")}
          </p>
        ) : (
          outputEntries.map(([name, value]) => (
            <StructuredValueTree
              key={name}
              value={value}
              rootLabel={outputLabels.get(name) ?? name}
              annotations={annotationsUnder(outputAnnotations, [name])}
              defaultExpandDepth={defaultExpandDepth}
              testId={`${testIdPrefix}-output-${name}`}
            />
          ))
        )}
        <FieldList
          summary={t("inspectionPanel.runData.notProduced")}
          fields={notProduced}
          testId={`${testIdPrefix}-not-produced`}
        />
      </Section>

      {hasContent(execution.logs.value) && (
        <details data-testid={`${testIdPrefix}-logs`}>
          <summary className="cursor-pointer select-none text-xs font-semibold">
            {t("inspectionPanel.runData.logs")}
          </summary>
          <StructuredValueTree
            value={execution.logs.value}
            rootLabel={t("inspectionPanel.runData.logs")}
            annotations={execution.logs.annotations}
            defaultExpandDepth={defaultExpandDepth}
            testId={`${testIdPrefix}-logs-tree`}
            className="mt-2"
          />
        </details>
      )}
    </div>
  );
}
