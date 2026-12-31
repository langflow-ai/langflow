import { type ReactNode, useCallback, useId, useMemo } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import StructuredValueTree from "@/components/core/structuredValueTree";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import type { FieldMappingOnMissing, FieldPathSegment } from "@/types/flow";
import {
  type FieldMappingTargetKind,
  type FieldPath,
  formatFieldPath,
  lookupFieldPath,
  MAX_FIELD_PATH_SEGMENTS,
  type ParseFieldPathResult,
  previewConversion,
} from "@/utils/field-mapping";
import { cn } from "@/utils/utils";

const PREVIEW_LIMIT = 200;

/** Compact text for a value in the preview, quoted so empty text stays visible. */
export function formatPreviewValue(value: unknown): string {
  let text: string;
  try {
    text = JSON.stringify(value) ?? String(value);
  } catch {
    text = String(value);
  }
  return text.length > PREVIEW_LIMIT
    ? `${text.slice(0, PREVIEW_LIMIT - 1)}…`
    : text;
}

export interface FieldMappingPickerProps {
  sourceName: string;
  outputLabel: string;
  fieldLabel: string;
  /** The latest output of the source, when it has run on the canvas. */
  sample: { value: unknown } | undefined;
  kinds: readonly FieldMappingTargetKind[];
  /** False when the field loads a global variable. */
  canFallBack: boolean;
  pathText: string;
  parsed: ParseFieldPathResult;
  /** True after the whole output was selected in the tree. */
  rootSelected: boolean;
  onPathTextChange: (text: string) => void;
  onSelectPath: (path: FieldPath) => void;
  onMissing: FieldMappingOnMissing;
  onOnMissingChange: (value: FieldMappingOnMissing) => void;
}

/**
 * Chooses one field of a structured output: from the latest output when the
 * source has run, or as a typed path. Shows what a run would pass and warns,
 * without blocking, when the latest output lacks the field or holds a value
 * the input can't take.
 */
export default function FieldMappingPicker({
  sourceName,
  outputLabel,
  fieldLabel,
  sample,
  kinds,
  canFallBack,
  pathText,
  parsed,
  rootSelected,
  onPathTextChange,
  onSelectPath,
  onMissing,
  onOnMissingChange,
}: FieldMappingPickerProps) {
  const { t } = useTranslation();
  const id = useId();
  const pathInputId = `${id}-path`;
  const pathHelpId = `${id}-path-help`;
  const pathErrorId = `${id}-path-error`;

  const path = parsed.ok ? parsed.path : null;
  const pathError = rootSelected
    ? t("fieldMapping.path.error.root")
    : !parsed.ok && parsed.error !== "empty"
      ? t(`fieldMapping.path.error.${parsed.error}`, {
          max: MAX_FIELD_PATH_SEGMENTS,
        })
      : null;

  const handleTreeSelect = useCallback(
    (selected: readonly FieldPathSegment[]) => onSelectPath(selected),
    [onSelectPath],
  );

  const lookup = useMemo(
    () => (sample && path ? lookupFieldPath(sample.value, path) : null),
    [sample, path],
  );
  const preview = useMemo(
    () => (lookup?.found ? previewConversion(lookup.value, kinds) : null),
    [lookup, kinds],
  );

  const listSegments = (path ?? [])
    .map((segment, index) => ({ segment, index }))
    .filter(
      (entry): entry is { segment: number; index: number } =>
        typeof entry.segment === "number",
    );

  const replaceSegment = (index: number, segment: number) => {
    if (!path) return;
    const next = [...path];
    next[index] = segment;
    onSelectPath(next);
  };

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <section className="flex flex-col gap-2">
        <h3 className="text-sm font-medium">
          {t("fieldMapping.sample.heading")}
        </h3>
        {sample ? (
          <StructuredValueTree
            value={sample.value}
            rootLabel={outputLabel}
            defaultExpandDepth={3}
            selectedPath={path}
            onSelectPath={handleTreeSelect}
            testId="field-mapping-sample-tree"
            className="max-h-64 overflow-auto"
          />
        ) : (
          <p
            className="text-sm text-muted-foreground"
            data-testid="field-mapping-no-sample"
          >
            {t("fieldMapping.sample.none", { source: sourceName })}
          </p>
        )}
      </section>

      <section className="flex flex-col gap-1.5">
        <Label htmlFor={pathInputId}>{t("fieldMapping.path.label")}</Label>
        <Input
          id={pathInputId}
          value={pathText}
          onChange={(event) => onPathTextChange(event.target.value)}
          placeholder={t("fieldMapping.path.placeholder")}
          aria-invalid={pathError ? true : undefined}
          aria-describedby={pathError ? pathErrorId : pathHelpId}
          className="font-mono"
          data-testid="field-mapping-path-input"
          spellCheck={false}
        />
        {pathError ? (
          <p
            id={pathErrorId}
            role="alert"
            className="text-xs text-destructive"
            data-testid="field-mapping-path-error"
          >
            {pathError}
          </p>
        ) : (
          <p id={pathHelpId} className="text-xs text-muted-foreground">
            {t("fieldMapping.path.help")}
          </p>
        )}
      </section>

      {listSegments.length > 0 && path && (
        <section
          className="flex flex-col gap-2"
          aria-label={t("fieldMapping.listItem.heading")}
        >
          {listSegments.map(({ segment, index }) => {
            const listLabel =
              formatFieldPath(path.slice(0, index)) || outputLabel;
            const indexInputId = `${id}-index-${index}`;
            const lastId = `${id}-last-${index}`;
            const isLast = segment === -1;
            return (
              <div
                key={index}
                className="flex flex-wrap items-center gap-2 text-sm"
                data-testid={`field-mapping-list-item-${index}`}
              >
                <Label htmlFor={indexInputId} className="font-normal">
                  {t("fieldMapping.listItem.label", { list: listLabel })}
                </Label>
                <Input
                  id={indexInputId}
                  type="number"
                  min={0}
                  step={1}
                  value={isLast ? "" : segment}
                  disabled={isLast}
                  onChange={(event) => {
                    const value = Number(event.target.value);
                    if (Number.isInteger(value) && value >= 0) {
                      replaceSegment(index, value);
                    }
                  }}
                  className="h-8 w-20 font-mono"
                  data-testid={`field-mapping-list-index-${index}`}
                />
                <div className="flex items-center gap-1.5">
                  <Checkbox
                    id={lastId}
                    checked={isLast}
                    onCheckedChange={(checked) =>
                      replaceSegment(index, checked === true ? -1 : 0)
                    }
                    data-testid={`field-mapping-list-last-${index}`}
                  />
                  <Label htmlFor={lastId} className="font-normal">
                    {t("fieldMapping.listItem.last")}
                  </Label>
                </div>
              </div>
            );
          })}
        </section>
      )}

      {path && sample && (
        <section
          className="flex flex-col gap-2 rounded-md border p-3 text-sm"
          aria-live="polite"
          data-testid="field-mapping-preview"
        >
          {lookup && !lookup.found ? (
            <Warning testId="field-mapping-warning-missing">
              {t("fieldMapping.warning.missing", {
                path: formatFieldPath(path),
              })}
            </Warning>
          ) : (
            lookup?.found && (
              <>
                <PreviewRow
                  label={t("fieldMapping.preview.sampleValue")}
                  value={formatPreviewValue(lookup.value)}
                  testId="field-mapping-preview-sample"
                />
                {preview?.ok && (
                  <PreviewRow
                    label={t("fieldMapping.preview.result", {
                      field: fieldLabel,
                      kind: t(`fieldMapping.kind.${preview.kind}`),
                    })}
                    value={formatPreviewValue(preview.value)}
                    testId="field-mapping-preview-result"
                  />
                )}
                {preview?.ok && preview.asJsonText && (
                  <Warning testId="field-mapping-warning-json-text">
                    {t("fieldMapping.warning.jsonText")}
                  </Warning>
                )}
                {preview && !preview.ok && (
                  <Warning testId="field-mapping-warning-incompatible">
                    {t("fieldMapping.warning.incompatible", {
                      expected: t(`fieldMapping.expected.${preview.expected}`),
                    })}
                  </Warning>
                )}
              </>
            )
          )}
        </section>
      )}

      <fieldset className="flex flex-col gap-2">
        <legend className="mb-2 text-sm font-medium">
          {t("fieldMapping.missing.label")}
        </legend>
        <RadioGroup
          value={onMissing}
          onValueChange={(value) =>
            onOnMissingChange(value as FieldMappingOnMissing)
          }
          className="gap-2"
        >
          <div className="flex items-center gap-2">
            <RadioGroupItem
              value="error"
              id={`${id}-missing-error`}
              data-testid="field-mapping-missing-error"
            />
            <Label htmlFor={`${id}-missing-error`} className="font-normal">
              {t("fieldMapping.missing.error")}
            </Label>
          </div>
          <div className="flex items-start gap-2">
            <RadioGroupItem
              value="default"
              id={`${id}-missing-default`}
              disabled={!canFallBack}
              aria-describedby={
                canFallBack ? undefined : `${id}-missing-default-help`
              }
              data-testid="field-mapping-missing-default"
            />
            <div className="flex flex-col gap-1">
              <Label
                htmlFor={`${id}-missing-default`}
                className={cn(
                  "font-normal",
                  !canFallBack && "text-muted-foreground",
                )}
              >
                {t("fieldMapping.missing.default")}
              </Label>
              {!canFallBack && (
                <span
                  id={`${id}-missing-default-help`}
                  className="text-xs text-muted-foreground"
                >
                  {t("fieldMapping.missing.defaultBlocked")}
                </span>
              )}
            </div>
          </div>
        </RadioGroup>
      </fieldset>
    </div>
  );
}

function PreviewRow({
  label,
  value,
  testId,
}: {
  label: string;
  value: string;
  testId: string;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5" data-testid={testId}>
      <span className="text-xs text-muted-foreground">{label}</span>
      <code className="whitespace-pre-wrap break-all font-mono text-xs">
        {value}
      </code>
    </div>
  );
}

function Warning({
  children,
  testId,
}: {
  children: ReactNode;
  testId: string;
}) {
  return (
    <p className="flex items-start gap-1.5 text-xs" data-testid={testId}>
      <ForwardedIconComponent
        name="TriangleAlert"
        className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent-amber-foreground"
      />
      <span>{children}</span>
    </p>
  );
}
