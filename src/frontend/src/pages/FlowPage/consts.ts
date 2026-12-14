import { DefaultEdge } from "@/CustomEdges";
import { CanvasGenericNode } from "@/CustomNodes/GenericNode";
import NoteNode from "@/CustomNodes/NoteNode";

/**
 * Shared ReactFlow node/edge type registrations used by the main canvas
 * (PageComponent).
 */
export const nodeTypes = {
  genericNode: CanvasGenericNode,
  noteNode: NoteNode,
};

export const edgeTypes = {
  default: DefaultEdge,
};
