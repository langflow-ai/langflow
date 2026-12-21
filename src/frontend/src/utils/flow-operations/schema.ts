/**
 * The node schema defines the view state and keyed lists of a flow.
 *
 * `node_schema.json` is a byte-identical copy of the engine's file in
 * `lfx.services.flow_operations`, so the editor and the server address a flow
 * the same way. A test checks the two files are the same.
 */

import raw from "./node_schema.json";

const WILDCARD = "*";

type KeyPath = (string | number)[];

/**
 * A list addressed by item key. Outputs use their name, tool actions use
 * their first tag, and table input rows use their `__id__`.
 * All three are ordered by numeric position, then by item key.
 */
export type KeyedList = {
  kind: "natural" | "table";
  key: KeyPath;
  position: string;
};

/** An item's key, or null when it has none. */
export function keyOf(list: KeyedList, item: unknown): string | null {
  let value: unknown = item;
  for (const part of list.key) {
    if (typeof part === "string" && isObject(value)) value = value[part];
    else if (
      typeof part === "number" &&
      Array.isArray(value) &&
      part >= 0 &&
      part < value.length
    )
      value = value[part];
    else return null;
  }
  return typeof value === "string" ? value : null;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

const tables = raw.keyed_lists.table_input;
const NATURAL_LISTS = raw.keyed_lists.named.map(
  (entry) =>
    [
      entry.path,
      {
        kind: "natural",
        key: entry.key,
        position: entry.position,
      } as KeyedList,
    ] as const,
);
const TABLE_PATH: string[] = tables.path;
const TABLE_WHEN_FIELD: Record<string, unknown>[] = tables.when_field;
const TABLE: KeyedList = {
  kind: "table",
  key: [tables.id],
  position: tables.position,
};

export const NODE_SCHEMA = {
  version: raw.version,
  /** The top-level flow keys that are not view state. Every other top-level key is. */
  flowGraphKeys: new Set<string>(raw.view_state.flow.except),
  nodeViewState: new Set<string>(raw.view_state.node),
  nodeViewStatePaths: raw.view_state.node_paths as string[][],
  templateViewState: new Set<string>(raw.view_state.template),
  fieldViewState: new Set<string>(raw.view_state.template_field),
  edgeViewState: new Set<string>(raw.view_state.edge),
  table: TABLE,
};

function samePath(left: readonly unknown[], right: readonly unknown[]) {
  return (
    left.length === right.length &&
    left.every((part, index) => part === right[index])
  );
}

/** The keyed list a node holds at `path`, or null if the schema declares none there. */
export function keyedListAt(
  node: unknown,
  path: readonly unknown[],
): KeyedList | null {
  if (!path.every((part) => typeof part === "string")) return null;
  for (const [listPath, list] of NATURAL_LISTS) {
    if (samePath(path, listPath)) return list;
  }
  if (path.length !== TABLE_PATH.length) return null;
  let wildcard = -1;
  for (let index = 0; index < path.length; index++) {
    if (TABLE_PATH[index] === WILDCARD) wildcard = index;
    else if (path[index] !== TABLE_PATH[index]) return null;
  }
  if (wildcard === -1) return TABLE;
  let field: unknown = node;
  for (const part of path.slice(0, wildcard + 1) as string[]) {
    field = isObject(field) ? field[part] : undefined;
  }
  if (
    isObject(field) &&
    TABLE_WHEN_FIELD.some((condition) =>
      Object.entries(condition).every(([key, value]) => field[key] === value),
    )
  )
    return TABLE;
  return null;
}
