import type { AllNodeType, EdgeType, FlowType } from "../flow";

export type addEscapedHandleIdsToEdgesType = {
  edges: EdgeType[];
};

export type updateEdgesHandleIdsType = {
  nodes: AllNodeType[];
  edges: EdgeType[];
};

export type generateFlowType = { newFlow: FlowType; removedEdges: EdgeType[] };

export type findLastNodeType = {
  nodes: AllNodeType[];
  edges: EdgeType[];
};
