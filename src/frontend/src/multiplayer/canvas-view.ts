/**
 * The editor's canvas as the session's `View`.
 *
 * Showing a graph keeps what belongs to the person looking: the keys the
 * engine treats as view state (selection, sizes, refreshed field options,
 * ...) are never recorded, so a remote edit cannot carry them, and the
 * canvas keeps its own. Nodes and edges that did not change keep their
 * objects, so React Flow redraws only what changed.
 */

import * as lfx from "lfx-native";
import { isEqual } from "lodash";
import useFlowStore from "@/stores/flowStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { AllNodeType, EdgeType } from "@/types/flow";
import type { View } from "./session";

type JsonObject = Record<string, unknown>;

type ViewStateSchema = {
  node: string[];
  node_paths: string[][];
  template: string[];
  template_field: string[];
  edge: string[];
};

let schema: ViewStateSchema | null = null;

/** The engine's view-state keys (read after the engine has loaded). */
function viewState(): ViewStateSchema {
  schema ??= (JSON.parse(lfx.nodeSchema()) as { view_state: ViewStateSchema })
    .view_state;
  return schema;
}

function isObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function getPath(value: unknown, path: string[]): unknown {
  let current = value;
  for (const key of path) {
    if (!isObject(current)) return undefined;
    current = current[key];
  }
  return current;
}

function copyKeys(target: JsonObject, source: JsonObject, keys: string[]) {
  for (const key of keys) {
    if (key in source) target[key] = source[key];
    else delete target[key];
  }
}

/** `next` with the view state of `shown`, the same node on the canvas now. */
export function withNodeViewState(
  next: JsonObject,
  shown: JsonObject,
): JsonObject {
  const state = viewState();
  copyKeys(next, shown, state.node);
  for (const path of state.node_paths) {
    const value = getPath(shown, path);
    const parent = getPath(next, path.slice(0, -1));
    if (isObject(parent) && value !== undefined)
      parent[path[path.length - 1]] = value;
  }
  const template = getPath(next, ["data", "node", "template"]);
  const shownTemplate = getPath(shown, ["data", "node", "template"]);
  if (isObject(template) && isObject(shownTemplate)) {
    for (const key of state.template) {
      if (key in shownTemplate) template[key] = shownTemplate[key];
    }
    for (const [name, field] of Object.entries(template)) {
      const shownField = shownTemplate[name];
      if (isObject(field) && isObject(shownField))
        copyKeys(field, shownField, state.template_field);
    }
  }
  return next;
}

/** A node new to this canvas: not selected, not being dragged. */
function withoutSelection(next: JsonObject): JsonObject {
  next.selected = false;
  delete next.dragging;
  delete next.resizing;
  return next;
}

export function mergeShown<T extends JsonObject>(
  next: T[],
  shown: T[],
  withState: (next: JsonObject, shown: JsonObject) => JsonObject,
): T[] {
  const byId = new Map(shown.map((item) => [item.id, item]));
  return next.map((item) => {
    const current = byId.get(item.id);
    if (!current) return withoutSelection(item) as T;
    const merged = withState(item, current) as T;
    return isEqual(merged, current) ? current : merged;
  });
}

function withEdgeViewState(next: JsonObject, shown: JsonObject): JsonObject {
  copyKeys(next, shown, viewState().edge);
  return next;
}

export function canvasView(): View {
  return {
    read() {
      const { nodes, edges } = useFlowStore.getState();
      return JSON.stringify({ nodes, edges });
    },
    show(graph) {
      const parsed = JSON.parse(graph) as {
        nodes: JsonObject[];
        edges: JsonObject[];
      };
      const store = useFlowStore.getState();
      const nodes = mergeShown(
        parsed.nodes,
        store.nodes as unknown as JsonObject[],
        withNodeViewState,
      ) as unknown as AllNodeType[];
      const edges = mergeShown(
        parsed.edges,
        store.edges as unknown as JsonObject[],
        withEdgeViewState,
      ) as unknown as EdgeType[];
      store.setNodesAndEdges(nodes, edges, { autoSave: false });
    },
    paused() {
      return useVersionPreviewStore.getState().previewLabel !== null;
    },
  };
}
