import type {
  ValueAnnotation,
  ValuePath,
} from "@/components/core/structuredValueTree";
import { isValuePathAncestor } from "@/components/core/structuredValueTree";
import type { ComponentRunRecord } from "@/controllers/API/queries/run-inspection";
import type { APITemplateType, OutputFieldType } from "@/types/api";
import { parseApiTimestamp } from "@/utils/dateTime";

/**
 * How long to keep asking for a run's record after the canvas build ends. The
 * server writes the record when the run ends, a moment after the build stream
 * closes, so the first read can miss it.
 */
export const RECORD_RETRY_WINDOW_MS = 10_000;
const RECORD_RETRY_MAX_DELAY_MS = 2_000;

// Template entries that are not inputs a run records.
const NON_INPUT_TEMPLATE_KEYS = new Set(["_type", "code"]);

/**
 * Poll delay for a record that is not written yet, or false to stop. Polls
 * back off from half a second and stop once `retryUntil` passes.
 */
export function recordRefetchInterval(
  record: ComponentRunRecord | undefined,
  successfulFetches: number,
  retryUntil: number | null,
  now: number = Date.now(),
): number | false {
  if (record?.state !== "run_not_found") return false;
  if (retryUntil === null || now >= retryUntil) return false;
  return Math.min(
    500 * 2 ** Math.max(successfulFetches - 1, 0),
    RECORD_RETRY_MAX_DELAY_MS,
  );
}

/** The vertex ID's random suffix (`ab12c` in `ChatInput-ab12c`), or the whole ID. */
export function shortComponentId(componentId: string): string {
  const index = componentId.lastIndexOf("-");
  return index > 0 && index < componentId.length - 1
    ? componentId.slice(index + 1)
    : componentId;
}

/** A run's start time: the time alone for today, otherwise the date too. */
export function formatRunTime(
  value: string | null | undefined,
  locale: string | undefined,
  now: Date = new Date(),
): string | null {
  const date = parseApiTimestamp(value);
  if (!date) return null;
  const sameDay = date.toDateString() === now.toDateString();
  return new Intl.DateTimeFormat(
    locale,
    sameDay
      ? { timeStyle: "medium" }
      : { dateStyle: "medium", timeStyle: "short" },
  ).format(date);
}

export interface NamedField {
  name: string;
  displayName: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Node fields with no value in the record: added after the run, or not traced. */
export function fieldsNotRecorded(
  template: APITemplateType | undefined,
  recordedInputs: unknown,
): NamedField[] {
  const recorded = isRecord(recordedInputs) ? recordedInputs : {};
  return Object.entries(template ?? {})
    .filter(
      ([name, field]) =>
        !NON_INPUT_TEMPLATE_KEYS.has(name) &&
        isRecord(field) &&
        !(name in recorded),
    )
    .map(([name, field]) => ({
      name,
      displayName:
        typeof field.display_name === "string" && field.display_name
          ? field.display_name
          : name,
    }));
}

/** Declared outputs the component did not return in this build. */
export function outputsNotProduced(
  outputs: OutputFieldType[] | undefined,
  recordedOutputs: unknown,
): NamedField[] {
  const recorded = isRecord(recordedOutputs) ? recordedOutputs : {};
  return (outputs ?? [])
    .filter((output) => !(output.name in recorded))
    .map((output) => ({
      name: output.name,
      displayName: output.display_name || output.name,
    }));
}

/** The annotations below `prefix`, with `prefix` removed from their paths. */
export function annotationsUnder(
  annotations: readonly ValueAnnotation[],
  prefix: ValuePath,
): ValueAnnotation[] {
  return annotations
    .filter(
      (annotation) =>
        isValuePathAncestor(prefix, annotation.path) ||
        (annotation.path.length === prefix.length &&
          prefix.every((segment, index) => segment === annotation.path[index])),
    )
    .map((annotation) => ({
      ...annotation,
      path: annotation.path.slice(prefix.length),
    }));
}

/** An object or array a string holds as JSON, or undefined. */
export function parseJsonText(value: unknown): unknown {
  if (typeof value !== "string") return undefined;
  const text = value.trim();
  if (!(text.startsWith("{") || text.startsWith("["))) return undefined;
  try {
    const parsed: unknown = JSON.parse(text);
    return typeof parsed === "object" && parsed !== null ? parsed : undefined;
  } catch {
    return undefined;
  }
}

/**
 * Text that earlier layers write in place of a secret. Matches
 * `REDACTION_MARKERS` in `langflow/services/tracing/inspection.py`, which masks
 * these strings in recorded values but cannot see inside JSON text.
 */
const REDACTION_MARKERS: ReadonlySet<string> = new Set([
  "**********",
  "*****",
  "***REDACTED***",
  "[REDACTED]",
]);

/** Replaces mask text with null and notes `redacted` at its path. */
function maskRedactionMarkers(
  value: unknown,
  path: ValuePath,
  notes: ValueAnnotation[],
): unknown {
  if (typeof value === "string") {
    if (!REDACTION_MARKERS.has(value)) return value;
    notes.push({ path, kind: "redacted" });
    return null;
  }
  if (Array.isArray(value)) {
    return value.map((item, index) =>
      maskRedactionMarkers(item, [...path, index], notes),
    );
  }
  if (isRecord(value)) {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [
        key,
        maskRedactionMarkers(item, [...path, key], notes),
      ]),
    );
  }
  return value;
}

/**
 * Replaces each top-level field whose text holds a JSON object or array with
 * the parsed value, so it shows as a tree. A field with an annotation stays as
 * recorded: shortened text is not valid JSON, and a masked value has no text.
 *
 * Mask text inside the parsed value becomes a `redacted` note, the way the
 * server treats it elsewhere, so the tree never shows it as data. The returned
 * annotations are the given ones plus those notes.
 */
export function parseJsonFields(
  value: unknown,
  annotations: readonly ValueAnnotation[],
): { value: unknown; parsed: string[]; annotations: ValueAnnotation[] } {
  if (!isRecord(value)) {
    return { value, parsed: [], annotations: [...annotations] };
  }
  const annotated = new Set(
    annotations
      .filter((annotation) => annotation.path.length === 1)
      .map((annotation) => annotation.path[0]),
  );
  const parsed: string[] = [];
  const notes: ValueAnnotation[] = [];
  const next: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    const json = annotated.has(key) ? undefined : parseJsonText(item);
    if (json === undefined) {
      next[key] = item;
    } else {
      next[key] = maskRedactionMarkers(json, [key], notes);
      parsed.push(key);
    }
  }
  return {
    value: parsed.length > 0 ? next : value,
    parsed,
    annotations: [...annotations, ...notes],
  };
}
