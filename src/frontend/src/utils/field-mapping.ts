/**
 * Canvas side of edge field mappings: one field of a JSON or Table output
 * passed into one input, such as the sender number of a trigger event into a
 * text field.
 *
 * The engine owns the run-time contract in `lfx.graph.edge.field_mapping`.
 * The eligibility, path, and conversion rules here mirror it so the canvas can
 * offer only connections the engine accepts and preview what a run will pass.
 * Keep the case tables in `__tests__/field-mapping.test.ts` in step with the
 * engine's `test_field_mapping.py`.
 *
 * This module must not import `reactflowUtils`, which imports it.
 */
import { formatValuePath } from "@/components/core/structuredValueTree/value-path";
import type { InputFieldType, OutputFieldType } from "@/types/api";
import type {
  AllNodeType,
  EdgeFieldMapping,
  EdgeType,
  FieldMappingOnMissing,
  FieldPathSegment,
  sourceHandleType,
  targetHandleType,
} from "@/types/flow";
import type { FlowPoolType } from "@/types/zustand/flow";

export const FIELD_MAPPING_VERSION = 1;
export const MAX_FIELD_PATH_SEGMENTS = 32;

export type FieldPath = readonly FieldPathSegment[];

/** Output types whose values have fields to map. */
const STRUCTURED_OUTPUT_TYPES = new Set(["Data", "JSON", "DataFrame", "Table"]);
const JSON_INPUT_TYPES = ["Data", "JSON"];
const TABLE_INPUT_TYPES = ["DataFrame", "Table"];
const MESSAGE_INPUT_TYPES = ["Message"];
/** Field types that never take a mapped value, even with a JSON or Table handle. */
const UNMAPPABLE_FIELD_TYPES = new Set([
  "auth",
  "code",
  "connect",
  "connection_ref",
  "file",
  "mcp",
  "model",
  "mustache",
  "prompt",
  "tools",
]);

export type FieldMappingTargetKind =
  | "text"
  | "integer"
  | "number"
  | "boolean"
  | "json"
  | "table"
  | "message";

const SCALAR_KINDS: Record<string, FieldMappingTargetKind> = {
  str: "text",
  int: "integer",
  float: "number",
  bool: "boolean",
};

/** Why a field can't receive a mapped value. */
export type FieldMappingTargetProblem =
  | "missingField"
  | "secret"
  | "list"
  | "advanced"
  | "toolMode"
  | "tools"
  | "dropdown"
  | "unsupportedType";

// ---------------------------------------------------------------------------
// Paths
// ---------------------------------------------------------------------------

/**
 * Formats a path for display, such as `payload.items[0].id` or
 * `headers["x-id"]`. Matches `format_field_path` in the engine.
 */
export const formatFieldPath = (path: FieldPath): string =>
  formatValuePath(path);

export type ParseFieldPathResult =
  | { ok: true; path: FieldPathSegment[] }
  | { ok: false; error: "empty" | "syntax" | "index" | "tooLong" };

const IDENTIFIER_START = /[A-Za-z_$]/;
const IDENTIFIER_PART = /[\w$]/;

/**
 * Reads a typed path back into segments. Accepts exactly what
 * `formatFieldPath` writes: identifiers joined by dots, `[0]` or `[-1]` for
 * list items, and `["any key"]` for keys that are not identifiers.
 */
export function parseFieldPath(text: string): ParseFieldPathResult {
  const source = text.trim();
  if (!source) return { ok: false, error: "empty" };
  const path: FieldPathSegment[] = [];
  let index = 0;

  const readIdentifier = (): string | null => {
    if (!IDENTIFIER_START.test(source[index] ?? "")) return null;
    const start = index;
    index += 1;
    while (index < source.length && IDENTIFIER_PART.test(source[index])) {
      index += 1;
    }
    return source.slice(start, index);
  };

  while (index < source.length) {
    const char = source[index];
    if (char === "[") {
      const close = findBracketEnd(source, index);
      if (close === -1) return { ok: false, error: "syntax" };
      const inner = source.slice(index + 1, close).trim();
      if (/^-?\d+$/.test(inner)) {
        const value = Number(inner);
        if (!Number.isSafeInteger(value)) return { ok: false, error: "syntax" };
        path.push(value);
      } else if (inner.startsWith('"')) {
        try {
          const key: unknown = JSON.parse(inner);
          if (typeof key !== "string") return { ok: false, error: "syntax" };
          path.push(key);
        } catch {
          return { ok: false, error: "syntax" };
        }
      } else {
        return { ok: false, error: "syntax" };
      }
      index = close + 1;
      continue;
    }
    if (path.length > 0) {
      if (char !== ".") return { ok: false, error: "syntax" };
      index += 1;
    }
    if (/\d/.test(source[index] ?? "")) return { ok: false, error: "index" };
    const key = readIdentifier();
    if (key === null) return { ok: false, error: "syntax" };
    path.push(key);
  }

  if (path.length > MAX_FIELD_PATH_SEGMENTS) {
    return { ok: false, error: "tooLong" };
  }
  return { ok: true, path };
}

/** Index of the `]` that closes the bracket at `open`, skipping quoted text. */
function findBracketEnd(source: string, open: number): number {
  let inString = false;
  for (let index = open + 1; index < source.length; index += 1) {
    const char = source[index];
    if (inString) {
      if (char === "\\") index += 1;
      else if (char === '"') inString = false;
    } else if (char === '"') {
      inString = true;
    } else if (char === "]") {
      return index;
    }
  }
  return -1;
}

export function createFieldMapping(
  path: FieldPath,
  onMissing: FieldMappingOnMissing = "error",
): EdgeFieldMapping {
  return { version: FIELD_MAPPING_VERSION, path: [...path], onMissing };
}

/**
 * The edge's mapping when its stored shape is one this version reads, or
 * null. A malformed or newer mapping is left on the edge untouched; the engine
 * reports it when the flow runs.
 */
export function readFieldMapping(
  raw: unknown,
): Required<EdgeFieldMapping> | null {
  if (raw === null || typeof raw !== "object") return null;
  const {
    version = FIELD_MAPPING_VERSION,
    path,
    onMissing = "error",
  } = raw as Partial<EdgeFieldMapping>;
  if (version !== FIELD_MAPPING_VERSION) return null;
  if (
    !Array.isArray(path) ||
    path.length === 0 ||
    path.length > MAX_FIELD_PATH_SEGMENTS ||
    !path.every(
      (segment) =>
        typeof segment === "string" ||
        (typeof segment === "number" && Number.isInteger(segment)),
    )
  ) {
    return null;
  }
  if (onMissing !== "error" && onMissing !== "default") return null;
  return { version, path, onMissing };
}

export const getEdgeFieldMapping = (
  edge: EdgeType | undefined,
): Required<EdgeFieldMapping> | null =>
  readFieldMapping(edge?.data?.fieldMapping);

export const isSameFieldMapping = (
  left: EdgeFieldMapping | null | undefined,
  right: EdgeFieldMapping | null | undefined,
): boolean => {
  if (!left || !right) return !left && !right;
  const a = readFieldMapping(left);
  const b = readFieldMapping(right);
  if (!a || !b) return JSON.stringify(left) === JSON.stringify(right);
  return (
    a.onMissing === b.onMissing &&
    a.path.length === b.path.length &&
    a.path.every((segment, index) => segment === b.path[index])
  );
};

/**
 * A copy of the edge with this mapping, or without one when `mapping` is null.
 * The handles, and so the edge id, stay the same.
 */
export function withFieldMapping(
  edge: EdgeType,
  mapping: EdgeFieldMapping | null,
): EdgeType {
  if (!edge.data) return edge;
  const { fieldMapping: _previous, ...data } = edge.data;
  return {
    ...edge,
    data: mapping ? { ...data, fieldMapping: mapping } : data,
  };
}

/** Shortens a long path for an edge label, keeping its last segments. */
export function shortenFieldPath(path: FieldPath, maxLength = 24): string {
  const full = formatFieldPath(path);
  if (full.length <= maxLength || path.length <= 2) return full;
  return `…${formatFieldPath(path.slice(-2))}`;
}

// ---------------------------------------------------------------------------
// Reading a value
// ---------------------------------------------------------------------------

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);

/**
 * A `Data` recorded whole: an empty output, or one nested inside another
 * value. All three of its model fields must be there, so a payload that only
 * happens to have `data` and `text_key` keys is read as it is.
 */
const isRecordedData = (
  value: unknown,
): value is { data: Record<string, unknown> } =>
  isPlainObject(value) &&
  isPlainObject(value.data) &&
  typeof value.text_key === "string" &&
  Object.hasOwn(value, "default_value") &&
  (value.default_value === null || typeof value.default_value === "string");

/**
 * One recorded value the way the engine reads it. Build outputs already hold
 * `Data.data` or table rows, but a `Data` recorded whole is unwrapped to its
 * `data` here. Matches `normalize_structured_value`.
 */
export function normalizeSampleValue(value: unknown): unknown {
  return isRecordedData(value) ? value.data : value;
}

/**
 * A recorded output with every `Data` in it unwrapped, so the fields the
 * picker shows are the ones a run reads.
 */
function normalizeSampleDeep(value: unknown): unknown {
  const normalized = normalizeSampleValue(value);
  if (Array.isArray(normalized)) return normalized.map(normalizeSampleDeep);
  if (isPlainObject(normalized)) {
    return Object.fromEntries(
      Object.entries(normalized).map(([key, item]) => [
        key,
        normalizeSampleDeep(item),
      ]),
    );
  }
  return normalized;
}

export type FieldLookup =
  | { found: true; value: unknown }
  | {
      found: false;
      /** The deepest path that could be read. */
      stoppedAt: FieldPathSegment[];
      container: unknown;
      segment: FieldPathSegment;
    };

/**
 * Reads `path` from a value. A text segment reads an object key and a number
 * reads a list item; anything else is missing. A recorded `Data` is unwrapped
 * at every step. Matches `lookup_field`.
 */
export function lookupFieldPath(value: unknown, path: FieldPath): FieldLookup {
  let current = normalizeSampleValue(value);
  for (let depth = 0; depth < path.length; depth += 1) {
    const segment = path[depth];
    if (
      typeof segment === "string" &&
      isPlainObject(current) &&
      Object.hasOwn(current, segment)
    ) {
      current = normalizeSampleValue(current[segment]);
      continue;
    }
    if (
      typeof segment === "number" &&
      Array.isArray(current) &&
      segment >= -current.length &&
      segment < current.length
    ) {
      current = normalizeSampleValue(current.at(segment));
      continue;
    }
    return {
      found: false,
      stoppedAt: path.slice(0, depth),
      container: current,
      segment,
    };
  }
  return { found: true, value: current };
}

// ---------------------------------------------------------------------------
// Eligibility
// ---------------------------------------------------------------------------

export const isStructuredOutputTypes = (
  types: readonly string[] | null | undefined,
): boolean => (types ?? []).some((type) => STRUCTURED_OUTPUT_TYPES.has(type));

type TargetField = Partial<InputFieldType> | null | undefined;

function classifyTarget(
  field: TargetField,
  nodeToolMode: boolean,
): {
  kinds: FieldMappingTargetKind[];
  problem: FieldMappingTargetProblem | null;
} {
  if (!field || typeof field !== "object") {
    return { kinds: [], problem: "missingField" };
  }
  const inputTypes = field.input_types ?? [];
  let problem: FieldMappingTargetProblem | null = null;
  if (field.password) problem = "secret";
  else if (field.list) problem = "list";
  else if (field.advanced) problem = "advanced";
  else if (field.tool_mode && nodeToolMode) problem = "toolMode";
  else if (inputTypes.includes("Tool")) problem = "tools";
  else if (Array.isArray(field.options)) problem = "dropdown";
  if (problem) return { kinds: [], problem };

  const scalar = SCALAR_KINDS[field.type ?? ""];
  // The scalar type wins: a text field that also accepts JSON receives text.
  if (scalar) return { kinds: [scalar], problem: null };
  const accepts = (types: string[]) =>
    types.some((type) => inputTypes.includes(type));
  if (
    !UNMAPPABLE_FIELD_TYPES.has(field.type ?? "") &&
    accepts([...JSON_INPUT_TYPES, ...TABLE_INPUT_TYPES])
  ) {
    const kinds: FieldMappingTargetKind[] = [];
    if (accepts(JSON_INPUT_TYPES)) kinds.push("json");
    if (accepts(TABLE_INPUT_TYPES)) kinds.push("table");
    if (accepts(MESSAGE_INPUT_TYPES)) kinds.push("message");
    return { kinds, problem: null };
  }
  return { kinds: [], problem: "unsupportedType" };
}

/**
 * The kinds of value a template field accepts, or none when it can't receive
 * a mapped value. Matches `mapping_target_kinds`.
 */
export const getMappingTargetKinds = (
  field: TargetField,
  nodeToolMode = false,
): FieldMappingTargetKind[] => classifyTarget(field, nodeToolMode).kinds;

export const getMappingTargetProblem = (
  field: TargetField,
  nodeToolMode = false,
): FieldMappingTargetProblem | null =>
  classifyTarget(field, nodeToolMode).problem;

/**
 * False when the mapping can't fall back to the field's saved value: a mapped
 * field never loads its global variable, so the run would receive the
 * variable's name. Matches `mapping_fallback_problem`.
 */
export const canFallBackToSavedValue = (field: TargetField): boolean =>
  !(field?.load_from_db && field?.value);

/** The output an edge maps from, when it has fields the engine can map. */
export function getMappableSourceOutput(
  node: AllNodeType | undefined,
  outputName: string | undefined,
): OutputFieldType | undefined {
  if (!node || node.type !== "genericNode" || !outputName) return undefined;
  const component = node.data.node;
  // Only component vertices resolve mappings in the engine.
  if (
    (component?.template as Record<string, unknown> | undefined)?._type !==
    "Component"
  ) {
    return undefined;
  }
  const output = component?.outputs?.find(({ name }) => name === outputName);
  // A loop hands each item to its body itself, so a mapping there is skipped.
  if (!output || output.allows_loop) return undefined;
  return isStructuredOutputTypes(output.types) ? output : undefined;
}

/**
 * Whether a connection between these handles may carry a field mapping. The
 * type names of the two handles don't matter; the rules above do.
 */
export function canMapConnection(
  sourceHandle: sourceHandleType | undefined,
  targetHandle: targetHandleType | undefined,
  nodes: AllNodeType[],
): boolean {
  if (!sourceHandle || !targetHandle) return false;
  // A loop feedback edge names an output, and the loop collects its value itself.
  if (targetHandle.output_types || !targetHandle.fieldName) return false;
  const sourceNode = nodes.find((node) => node.id === sourceHandle.id);
  if (!getMappableSourceOutput(sourceNode, sourceHandle.name)) return false;
  const targetNode = nodes.find((node) => node.id === targetHandle.id);
  if (!targetNode || targetNode.type !== "genericNode") return false;
  const component = targetNode.data.node;
  const field = component?.template?.[targetHandle.fieldName];
  return getMappingTargetKinds(field, Boolean(component?.tool_mode)).length > 0;
}

// ---------------------------------------------------------------------------
// Converting a value for its input
// ---------------------------------------------------------------------------

/** What a value had to be, in the engine's words for its error message. */
export type FieldMappingExpectation =
  | "integer"
  | "number"
  | "boolean"
  | "table";

export class IncompatibleValueError extends Error {
  constructor(
    readonly expected: FieldMappingExpectation,
    readonly value: unknown,
  ) {
    super(`expected ${expected}`);
    // Keeps `instanceof` working where classes are compiled down to ES5.
    Object.setPrototypeOf(this, IncompatibleValueError.prototype);
    this.name = "IncompatibleValueError";
  }
}

const INTEGER_TEXT = /^[+-]?\d+$/;
const NUMBER_TEXT = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;

const isRows = (value: unknown): value is Record<string, unknown>[] =>
  Array.isArray(value) && value.every(isPlainObject);

const isScalar = (value: unknown): boolean =>
  value === null ||
  typeof value === "string" ||
  typeof value === "number" ||
  typeof value === "boolean";

function asText(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === null || value === undefined) return "";
  if (typeof value === "boolean") return value ? "true" : "false";
  return JSON.stringify(value) ?? String(value);
}

function parseNumberText(text: string): number | null {
  const trimmed = text.trim();
  if (INTEGER_TEXT.test(trimmed) || NUMBER_TEXT.test(trimmed)) {
    const number = Number(trimmed);
    return Number.isFinite(number) ? number : null;
  }
  return null;
}

function asNumber(value: unknown, expected: "integer" | "number"): number {
  const number = typeof value === "string" ? parseNumberText(value) : value;
  if (typeof number === "number" && Number.isFinite(number)) {
    if (expected === "number" || Number.isInteger(number)) return number;
  }
  throw new IncompatibleValueError(expected, value);
}

function asBoolean(value: unknown): boolean {
  if (typeof value === "boolean") return value;
  if (typeof value === "string") {
    const text = value.trim().toLowerCase();
    if (text === "true" || text === "false") return text === "true";
  }
  throw new IncompatibleValueError("boolean", value);
}

/**
 * Picks the kind a value becomes among the kinds its input accepts. A field
 * with one kind always gets it; otherwise the value's shape decides. Matches
 * `choose_target_kind`.
 */
export function chooseTargetKind(
  value: unknown,
  kinds: readonly FieldMappingTargetKind[],
): FieldMappingTargetKind {
  if (kinds.length === 0) {
    throw new Error("the field accepts no mapped value");
  }
  if (kinds.length === 1) return kinds[0];
  if (kinds.includes("table") && isRows(value)) return "table";
  if (kinds.includes("json") && isPlainObject(value)) return "json";
  if (kinds.includes("message") && isScalar(value)) return "message";
  if (kinds.includes("json")) return "json";
  if (kinds.includes("message")) return "message";
  return kinds[0];
}

/**
 * The plain value a run passes for this kind: text for text and messages, a
 * number, a boolean, the JSON object, or table rows. Matches
 * `convert_mapped_value`.
 *
 * @throws IncompatibleValueError when the value can't become that kind.
 */
export function convertMappedValue(
  value: unknown,
  kind: FieldMappingTargetKind,
): unknown {
  switch (kind) {
    case "text":
    case "message":
      return asText(value);
    case "integer":
    case "number":
      return asNumber(value, kind);
    case "boolean":
      return asBoolean(value);
    case "json":
      return isPlainObject(value) ? value : { result: value ?? null };
    case "table":
      if (isRows(value)) return value;
      throw new IncompatibleValueError("table", value);
  }
}

export type ConversionPreview =
  | {
      ok: true;
      kind: FieldMappingTargetKind;
      value: unknown;
      /** An object or list becomes JSON text in a text input. */
      asJsonText: boolean;
    }
  | {
      ok: false;
      kind: FieldMappingTargetKind;
      expected: FieldMappingExpectation;
    };

/** What a run would pass for this sample value, or why it would stop. */
export function previewConversion(
  value: unknown,
  kinds: readonly FieldMappingTargetKind[],
): ConversionPreview | null {
  if (kinds.length === 0) return null;
  const kind = chooseTargetKind(value, kinds);
  try {
    return {
      ok: true,
      kind,
      value: convertMappedValue(value, kind),
      asJsonText:
        (kind === "text" || kind === "message") &&
        value !== null &&
        typeof value === "object",
    };
  } catch (error) {
    if (error instanceof IncompatibleValueError) {
      return { ok: false, kind, expected: error.expected };
    }
    throw error;
  }
}

// ---------------------------------------------------------------------------
// Samples
// ---------------------------------------------------------------------------

/**
 * The latest canvas build output of a node, the way the output panel shows
 * it, or undefined when the node has not run or the output failed. Samples
 * only help pick a path; the flow never stores them.
 */
export function getLatestOutputSample(
  flowPool: FlowPoolType | undefined,
  nodeId: string,
  outputName: string,
): { value: unknown } | undefined {
  const builds = flowPool?.[nodeId];
  const latest = builds?.[builds.length - 1];
  const output = latest?.data?.outputs?.[outputName] as
    | { type?: string; message?: unknown }
    | undefined;
  if (!output || output.type === "error") return undefined;
  const value = normalizeSampleDeep(output.message);
  if (value === null || typeof value !== "object") return undefined;
  return { value };
}

export type FieldMappingSampleStatus =
  | "noSample"
  | "ok"
  | "missing"
  | "incompatible";

/** How the mapping fares against the latest sample, for warnings. */
export function checkMappingAgainstSample(
  sample: { value: unknown } | undefined,
  path: FieldPath,
  kinds: readonly FieldMappingTargetKind[],
): FieldMappingSampleStatus {
  if (!sample) return "noSample";
  const lookup = lookupFieldPath(sample.value, path);
  if (!lookup.found) return "missing";
  const preview = previewConversion(lookup.value, kinds);
  return preview && !preview.ok ? "incompatible" : "ok";
}
