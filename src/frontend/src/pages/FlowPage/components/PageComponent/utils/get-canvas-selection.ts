import type { DefaultEdgeOptions } from "@xyflow/react";

/** Edges on a canvas that allows selection only for inspection. */
const INSPECT_ONLY_EDGE_OPTIONS: DefaultEdgeOptions = { selectable: false };
/**
 * Edges on every other canvas. React Flow skips a prop that turns undefined,
 * so leaving the options out would keep the inspect-only ones in its store:
 * every flow opens read-only until its permissions load, and its edges would
 * stay unselectable from then on.
 */
const EDGE_OPTIONS: DefaultEdgeOptions = {};

export interface CanvasSelectionInput {
  /** A saved version is shown in place of the flow. */
  isPreviewActive: boolean;
  /** Edits are off: the flow is locked, read-only for this user, or being changed. */
  effectiveLocked: boolean;
  /** An agent or the assistant is changing the flow right now. */
  isBeingChanged: boolean;
}

export interface CanvasSelection {
  elementsSelectable: boolean;
  /**
   * Selection is on only so the builder can inspect a component's run data.
   * The canvas adds the `canvas-inspect-only` class, which keeps everything
   * inside a node, and every note, from taking pointer events.
   */
  inspectOnly: boolean;
  /** Null turns off Shift-drag box selection; undefined keeps the default. */
  selectionKeyCode: null | undefined;
  /** Keeps edges from being selected on an inspect-only canvas. */
  defaultEdgeOptions: DefaultEdgeOptions;
}

/**
 * How the canvas lets the builder select components.
 *
 * A locked or read-only canvas still lets the builder select one component,
 * so the inspection panel can show its run data. Nothing else changes there:
 * dragging, connecting, deleting, box selection, notes, edges, and the node
 * toolbar stay off. Selection stays off while an agent or the assistant is
 * changing the flow, and while a saved version is shown.
 */
export function getCanvasSelection({
  isPreviewActive,
  effectiveLocked,
  isBeingChanged,
}: CanvasSelectionInput): CanvasSelection {
  const elementsSelectable = !isPreviewActive && !isBeingChanged;
  const inspectOnly = elementsSelectable && effectiveLocked;
  return {
    elementsSelectable,
    inspectOnly,
    selectionKeyCode: inspectOnly ? null : undefined,
    defaultEdgeOptions: inspectOnly ? INSPECT_ONLY_EDGE_OPTIONS : EDGE_OPTIONS,
  };
}
