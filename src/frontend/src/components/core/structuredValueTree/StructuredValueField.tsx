import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { cn } from "@/utils/utils";
import type {
  ValueAnnotation,
  ValueAnnotationIndex,
} from "./value-annotations";
import {
  formatValuePath,
  isSameValuePath,
  isValuePathAncestor,
  type ValuePath,
  valuePathKey,
} from "./value-path";

export const PAGE_SIZE = 50;

const NO_ANNOTATIONS: readonly ValueAnnotation[] = [];

export type SelectValuePath = (
  path: ValuePath,
  value: unknown,
  annotations: readonly ValueAnnotation[],
) => void;

/** Settings shared by every field in one tree. */
export interface StructuredValueTreeSettings {
  annotations: ValueAnnotationIndex;
  defaultExpandDepth: number;
  rootLabel: string;
  selectedPath?: ValuePath | null;
  onSelectPath?: SelectValuePath;
}

type ValueType =
  | "object"
  | "array"
  | "string"
  | "number"
  | "boolean"
  | "null"
  | "unknown";

function valueTypeOf(value: unknown): ValueType {
  if (value === null) return "null";
  if (Array.isArray(value)) return "array";
  if (typeof value === "object") return "object";
  if (typeof value === "string") return "string";
  if (typeof value === "number") return "number";
  if (typeof value === "boolean") return "boolean";
  return "unknown";
}

/**
 * Starts a collection with enough children visible to show the selected
 * descendant, so a picker reopened on a saved path does not hide it behind
 * "Show more".
 */
function initialVisibleCount(
  value: unknown,
  path: ValuePath,
  selectedPath: ValuePath | null | undefined,
): number {
  if (
    !selectedPath ||
    value === null ||
    typeof value !== "object" ||
    !isValuePathAncestor(path, selectedPath)
  ) {
    return PAGE_SIZE;
  }
  const segment = selectedPath[path.length];
  const index = Array.isArray(value)
    ? typeof segment === "number"
      ? segment
      : -1
    : typeof segment === "string"
      ? Object.keys(value).indexOf(segment)
      : -1;
  return index < PAGE_SIZE
    ? PAGE_SIZE
    : (Math.floor(index / PAGE_SIZE) + 1) * PAGE_SIZE;
}

/** A quiet tag for facts about the value: its type, or that it is empty. */
function FieldTag({
  children,
  testId,
}: {
  children: ReactNode;
  testId?: string;
}) {
  return (
    <span
      className="rounded border px-1 font-sans text-[11px] text-muted-foreground"
      data-testid={testId}
    >
      {children}
    </span>
  );
}

/** A stronger tag for values that are not shown exactly as produced. */
function NoticeTag({
  children,
  testId,
}: {
  children: ReactNode;
  testId: string;
}) {
  return (
    <span
      className="rounded border border-dashed border-muted-foreground px-1 font-sans text-[11px] font-medium text-foreground"
      data-testid={testId}
    >
      {children}
    </span>
  );
}

export function StructuredValueField({
  label,
  value,
  path,
  depth,
  settings,
}: {
  label: string;
  value: unknown;
  path: ValuePath;
  depth: number;
  settings: StructuredValueTreeSettings;
}) {
  const { t } = useTranslation();
  const collection = value !== null && typeof value === "object";
  const array = Array.isArray(value);
  const [expanded, setExpanded] = useState(
    () =>
      depth < settings.defaultExpandDepth ||
      isValuePathAncestor(path, settings.selectedPath),
  );
  const [visibleCount, setVisibleCount] = useState(() =>
    initialVisibleCount(value, path, settings.selectedPath),
  );
  const annotations =
    settings.annotations.size > 0
      ? (settings.annotations.get(valuePathKey(path)) ?? NO_ANNOTATIONS)
      : NO_ANNOTATIONS;
  const redacted = annotations.some(({ kind }) => kind === "redacted");
  const unserializable = annotations.some(
    ({ kind }) => kind === "unserializable",
  );
  const truncation = annotations.find(({ kind }) => kind === "truncated");
  // A masked value is never rendered, and an unserializable one has nothing
  // to show when the recorder left no stand-in for it.
  const hidden = redacted || (unserializable && value == null);

  const keys = collection && !array ? Object.keys(value) : [];
  const count = array ? value.length : keys.length;
  const type = valueTypeOf(value);
  const empty = value === "" || (collection && count === 0);
  const selected =
    settings.onSelectPath !== undefined &&
    isSameValuePath(path, settings.selectedPath);

  const truncatedLength = truncation?.original_length;
  const notices: ReactNode[] = [];
  if (redacted) {
    notices.push(
      <NoticeTag key="redacted" testId="structured-value-redacted">
        {t("structuredValue.redacted")}
      </NoticeTag>,
    );
  }
  if (truncation && !redacted) {
    notices.push(
      <NoticeTag key="truncated" testId="structured-value-truncated">
        {typeof truncatedLength === "number" && typeof value === "string"
          ? t("structuredValue.truncatedCharacters", {
              count: truncatedLength,
            })
          : typeof truncatedLength === "number" && array
            ? t("structuredValue.truncatedItems", { count: truncatedLength })
            : t("structuredValue.truncated")}
      </NoticeTag>,
    );
  }
  if (unserializable && !redacted) {
    notices.push(
      <NoticeTag key="unserializable" testId="structured-value-unserializable">
        {t("structuredValue.unserializable")}
      </NoticeTag>,
    );
  }
  if (empty && !hidden) {
    notices.push(
      <FieldTag key="empty" testId="structured-value-empty">
        {t("structuredValue.empty")}
      </FieldTag>,
    );
  }

  const name = <span className="font-medium">{label || '""'}</span>;
  const typeLabel = <FieldTag>{t(`structuredValue.type.${type}`)}</FieldTag>;

  let content: ReactNode;
  if (hidden || !collection || count === 0) {
    const text = collection
      ? array
        ? "[]"
        : "{}"
      : typeof value === "string"
        ? JSON.stringify(value)
        : String(value);
    content = (
      <div
        className={cn(
          "flex flex-wrap items-baseline gap-x-2 px-1 py-1",
          selected && "rounded bg-accent",
        )}
      >
        {name}
        {!hidden && typeLabel}
        {notices}
        {!hidden && (
          <code className="whitespace-pre-wrap break-all">{text}</code>
        )}
      </div>
    );
  } else {
    const remaining = Math.max(0, count - visibleCount);
    content = (
      <details
        open={expanded}
        onToggle={(event) => {
          if (event.target === event.currentTarget) {
            setExpanded(event.currentTarget.open);
          }
        }}
      >
        <summary
          className={cn(
            "cursor-pointer rounded px-1 py-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            selected && "bg-accent",
          )}
        >
          {name} {typeLabel}{" "}
          <span className="font-sans text-muted-foreground">
            {t(array ? "structuredValue.items" : "structuredValue.fields", {
              count,
            })}
          </span>
          {notices.length > 0 && " "}
          {notices.length > 0 && (
            <span className="inline-flex flex-wrap gap-x-2">{notices}</span>
          )}
        </summary>
        {expanded && (
          <ul
            className={
              depth < 8
                ? "ml-2 border-l border-border pl-2"
                : "border-l border-border"
            }
          >
            {Array.from(
              { length: Math.min(visibleCount, count) },
              (_, index) => {
                const segment = array ? index : keys[index];
                return (
                  <StructuredValueField
                    key={String(segment)}
                    label={array ? `[${index}]` : (segment as string)}
                    value={(value as Record<string | number, unknown>)[segment]}
                    path={[...path, segment]}
                    depth={depth + 1}
                    settings={settings}
                  />
                );
              },
            )}
            {remaining > 0 && (
              <li>
                <Button
                  variant="ghost"
                  size="sm"
                  ignoreTitleCase
                  onClick={() => setVisibleCount((count) => count + PAGE_SIZE)}
                >
                  {t("structuredValue.showMore", {
                    count: Math.min(PAGE_SIZE, remaining),
                  })}
                </Button>
              </li>
            )}
          </ul>
        )}
      </details>
    );
  }

  const formattedPath = formatValuePath(path);
  const onSelectPath = settings.onSelectPath;
  return (
    <li className="min-w-0" data-value-path={formattedPath}>
      {onSelectPath ? (
        <div className="flex items-start gap-1">
          <div className="min-w-0 flex-1">{content}</div>
          <Button
            variant="ghost"
            size="xs"
            ignoreTitleCase
            className="h-6 shrink-0 px-2 font-sans text-xs"
            aria-pressed={selected}
            aria-label={t("structuredValue.selectPath", {
              path: formattedPath || settings.rootLabel,
            })}
            data-testid="structured-value-select"
            onClick={() => onSelectPath(path, value, annotations)}
          >
            {t("structuredValue.select")}
          </Button>
        </div>
      ) : (
        content
      )}
    </li>
  );
}
