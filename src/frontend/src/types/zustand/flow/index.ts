// biome-ignore-all lint/suspicious/noExplicitAny: pre-existing legacy flow-store types predate this rule; the HITL change only added typed fields
import type {
  Connection,
  Node,
  OnEdgesChange,
  OnNodesChange,
  ReactFlowInstance,
  Viewport,
} from "@xyflow/react";
import type { SaveFlowOptions } from "@/hooks/flows/use-save-flow";
import type {
  AllNodeType,
  EdgeFieldMapping,
  EdgeType,
  FlowType,
} from "@/types/flow";
import type { Message } from "@/types/messages";
import type { BuildStatus, EventDeliveryType } from "../../../constants/enums";
import type { LogsLogType, VertexBuildTypeAPI } from "../../api";
import type { ChatInputType, ChatOutputType } from "../../chat";
import type { FlowState } from "../../tabs";

export type FlowPoolObjectType = {
  timestamp: string;
  valid: boolean;
  messages: Array<ChatOutputType | ChatInputType> | [];
  data: {
    // biome-ignore lint/suspicious/noExplicitAny: pre-existing loose store payload; not introduced by this PR (file touched only to add setNodesAndEdges)
    artifacts: any | ChatOutputType | ChatInputType;
    // biome-ignore lint/suspicious/noExplicitAny: pre-existing loose store payload; not introduced by this PR (file touched only to add setNodesAndEdges)
    results: any | ChatOutputType | ChatInputType;
  };
  duration?: string;
  progress?: number;
  id: string;
  buildId: string;
};

// A store write that is not the user's edit - a template refresh on mount, a
// model-input refresh after load - still belongs on the canvas but must not
// trigger a save. Autosaving it writes the flow on someone's behalf, which
// under an edit precondition would also take their turn to write.
export type FlowMutationOptions = { autoSave?: boolean };

export type FlowPoolObjectTypeNew = {
  timestamp: string;
  valid: boolean;
  data: {
    // biome-ignore lint/suspicious/noExplicitAny: pre-existing loose store payload; not introduced by this PR (file touched only to add setNodesAndEdges)
    outputs?: any | ChatOutputType | ChatInputType;
    // biome-ignore lint/suspicious/noExplicitAny: pre-existing loose store payload; not introduced by this PR (file touched only to add setNodesAndEdges)
    results: any | ChatOutputType | ChatInputType;
  };
  duration?: string;
  progress?: number;
  //retrieve component type from id
  id: string;
  buildId: string;
};

export type VertexLayerElementType = {
  id: string;
  reference?: string;
};

export type FlowPoolType = {
  [key: string]: Array<VertexBuildTypeAPI>;
};

export type ComponentsToUpdateType = {
  id: string;
  /** Registry type, needed to ask whether a policy names this component. */
  type?: string;
  icon?: string;
  display_name: string;
  outdated: boolean;
  blocked: boolean;
  breakingChange: boolean;
  userEdited: boolean;
  /** Retired components are reported on the component, never updated. */
  retired?: boolean;
  retiredIn?: string;
  replacement?: string[];
};

export type AutoSaveFlowType = ((flow?: FlowType) => void) & {
  cancel: () => void;
  flush: () => Promise<void> | void;
  // Saves `flow` after every pending and in-flight save; later autosaves wait
  // for it. Rejects when that save fails.
  enqueue: (flow: FlowType, options?: SaveFlowOptions) => Promise<void>;
};

export type FlowStoreType = {
  /** True once a user-originated mutation has landed since this flow was loaded. */
  userEditedSinceLoad: boolean;
  dismissedNodes: string[];
  addDismissedNodes: (dismissedNodes: string[]) => void;
  removeDismissedNodes: (dismissedNodes: string[]) => void;
  dismissedNodesLegacy: string[];
  addDismissedNodesLegacy: (dismissedNodes: string[]) => void;
  //key x, y
  positionDictionary: { [key: number]: number };
  isPositionAvailable: (position: { x: number; y: number }) => boolean;
  setPositionDictionary: (positionDictionary: {
    [key: number]: number;
  }) => void;
  fitViewNode: (nodeId: string) => void;
  /** Set by `requestFitView`; the canvas fits once every node is measured. */
  fitViewRequest: { id: number; onFitted?: () => void };
  requestFitView: (onFitted?: () => void) => void;
  autoSaveFlow: AutoSaveFlowType | undefined;
  componentsToUpdate: ComponentsToUpdateType[];
  setComponentsToUpdate: (
    update:
      | ComponentsToUpdateType[]
      | ((oldState: ComponentsToUpdateType[]) => ComponentsToUpdateType[]),
  ) => void;
  updateComponentsToUpdate: (nodes: AllNodeType[], edges?: EdgeType[]) => void;
  onFlowPage: boolean;
  setOnFlowPage: (onFlowPage: boolean) => void;
  flowPool: FlowPoolType;
  setHasIO: (hasIO: boolean) => void;
  setInputs: (
    inputs: Array<{ type: string; id: string; displayName: string }>,
  ) => void;
  setOutputs: (
    outputs: Array<{ type: string; id: string; displayName: string }>,
  ) => void;
  inputs: Array<{
    type: string;
    id: string;
    displayName: string;
  }>;
  outputs: Array<{
    type: string;
    id: string;
    displayName: string;
  }>;
  hasIO: boolean;
  setFlowPool: (flowPool: FlowPoolType) => void;
  addDataToFlowPool: (data: VertexBuildTypeAPI, nodeId: string) => void;
  appendLogToFlowPool: (
    nodeId: string,
    outputName: string,
    log: LogsLogType,
  ) => void;
  CleanFlowPool: () => void;
  isBuilding: boolean;
  buildStartTime: number | null;
  buildDuration: number | null;
  buildingFlowId: string | null;
  buildingSessionId: string | null;
  isPending: boolean;
  awaitingInput: boolean;
  setIsBuilding: (isBuilding: boolean) => void;
  setAwaitingInput: (awaitingInput: boolean) => void;
  setBuildStartTime: (time: number) => void;
  setBuildDuration: (duration: number) => void;
  setBuildingSession: (flowId: string | null, sessionId: string | null) => void;
  setPending: (isPending: boolean) => void;
  resetFlow: (flow: FlowType | undefined) => void;
  resetFlowState: () => void;
  reactFlowInstance: ReactFlowInstance<AllNodeType, EdgeType> | null;
  setReactFlowInstance: (
    newState: ReactFlowInstance<AllNodeType, EdgeType>,
  ) => void;
  flowState: FlowState | undefined;
  setFlowState: (
    state:
      | FlowState
      | undefined
      | ((oldState: FlowState | undefined) => FlowState),
  ) => void;
  nodes: AllNodeType[];
  edges: EdgeType[];
  onNodesChange: OnNodesChange<AllNodeType>;
  onEdgesChange: OnEdgesChange<EdgeType>;
  setNodes: (
    update: AllNodeType[] | ((oldState: AllNodeType[]) => AllNodeType[]),
    options?: FlowMutationOptions,
  ) => void;
  setEdges: (
    update: EdgeType[] | ((oldState: EdgeType[]) => EdgeType[]),
    options?: FlowMutationOptions,
  ) => void;
  setNodesAndEdges: (
    nodes: AllNodeType[],
    edges: EdgeType[],
    options?: FlowMutationOptions,
  ) => void;
  setNode: (
    id: string,
    update: AllNodeType | ((oldState: AllNodeType) => AllNodeType),
    isUserChange?: boolean,
    callback?: () => void,
    options?: FlowMutationOptions,
  ) => void;
  getNode: (id: string) => AllNodeType | undefined;
  deleteNode: (nodeId: string | Array<string>) => void;
  deleteEdge: (edgeId: string | Array<string>) => void;
  paste: (
    // biome-ignore lint/suspicious/noExplicitAny: pre-existing loose store payload; not introduced by this PR (file touched only to add setNodesAndEdges)
    selection: { nodes: any; edges: any },
    position: { x: number; y: number; paneX?: number; paneY?: number },
  ) => void;
  // biome-ignore lint/suspicious/noExplicitAny: pre-existing loose store payload; not introduced by this PR (file touched only to add setNodesAndEdges)
  lastCopiedSelection: { nodes: any; edges: any } | null;
  setLastCopiedSelection: (
    // biome-ignore lint/suspicious/noExplicitAny: pre-existing loose store payload; not introduced by this PR (file touched only to add setNodesAndEdges)
    newSelection: { nodes: any; edges: any } | null,
    isCrop?: boolean,
  ) => void;
  cleanFlow: () => void;
  setFilterEdge: (newState) => void;
  // biome-ignore lint/suspicious/noExplicitAny: pre-existing loose store payload; not introduced by this PR (file touched only to add setNodesAndEdges)
  getFilterEdge: any[];
  setFilterComponent: (newState) => void;
  getFilterComponent: string;
  rightClickedNodeId: string | null;
  setRightClickedNodeId: (nodeId: string | null) => void;
  /**
   * Adds an edge for the connection. A connection that can pass only one
   * field of its output opens the field picker instead, unless the mapping
   * to store is given.
   */
  onConnect: (connection: Connection, fieldMapping?: EdgeFieldMapping) => void;
  unselectAll: () => void;
  playgroundPage: boolean;
  setPlaygroundPage: (playgroundPage: boolean) => void;
  buildInfo: { error?: string[]; success?: boolean } | null;
  setBuildInfo: (
    buildInfo: { error?: string[]; success?: boolean } | null,
  ) => void;
  pastBuildFlowParams: {
    startNodeId?: string;
    stopNodeId?: string;
    input_value?: string;
    files?: string[];
    silent?: boolean;
    session?: string;
    stream?: boolean;
    eventDelivery?: EventDeliveryType;
  } | null;
  buildFlow: ({
    startNodeId,
    stopNodeId,
    input_value,
    files,
    silent,
    session,
    stream,
    eventDelivery,
    onUserMessage,
  }: {
    startNodeId?: string;
    stopNodeId?: string;
    input_value?: string;
    files?: string[];
    silent?: boolean;
    session?: string;
    stream?: boolean;
    eventDelivery?: EventDeliveryType;
    onUserMessage?: (message: Message) => void;
  }) => Promise<void>;
  getFlow: () => { nodes: Node[]; edges: EdgeType[]; viewport: Viewport };
  updateVerticesBuild: (
    vertices: {
      verticesIds: string[];
      verticesLayers: VertexLayerElementType[][];
      runId?: string;
      verticesToRun: string[];
    } | null,
  ) => void;
  addToVerticesBuild: (vertices: string[]) => void;
  removeFromVerticesBuild: (vertices: string[]) => void;
  verticesBuild: {
    verticesIds: string[];
    verticesLayers: VertexLayerElementType[][];
    runId?: string;
    verticesToRun: string[];
  } | null;
  updateBuildStatus: (
    nodeIdList: string[],
    status: BuildStatus,
    branchSkip?: { skippedBy: string; takenOutputs: string[] },
  ) => void;
  revertBuiltStatusFromBuilding: () => void;
  flowBuildStatus: {
    [key: string]: {
      status: BuildStatus;
      timestamp?: string;
      /** The branch component (If-Else, Smart Router) whose route skipped this node. */
      skippedBy?: string;
      /** The outputs of `skippedBy` that the router took instead. */
      takenOutputs?: string[];
    };
  };
  updateFlowPool: (
    nodeId: string,
    data: VertexBuildTypeAPI | ChatOutputType | ChatInputType,
    buildId?: string,
  ) => void;
  getNodePosition: (nodeId: string) => { x: number; y: number };
  updateFreezeStatus: (nodeIds: string[], freeze: boolean) => void;
  currentFlow: FlowType | undefined;
  setCurrentFlow: (flow: FlowType | undefined) => void;
  updateCurrentFlow: ({
    nodes,
    edges,
    viewport,
  }: {
    nodes?: AllNodeType[];
    edges?: EdgeType[];
    viewport?: Viewport;
  }) => void;
  handleDragging:
    | {
        source: string | undefined;
        sourceHandle: string | undefined;
        target: string | undefined;
        targetHandle: string | undefined;
        type: string;
        color: string;
      }
    | undefined;
  setHandleDragging: (
    data:
      | {
          source: string | undefined;
          sourceHandle: string | undefined;
          target: string | undefined;
          targetHandle: string | undefined;
          type: string;
          color: string;
        }
      | undefined,
  ) => void;

  filterType:
    | {
        source: string | undefined;
        sourceHandle: string | undefined;
        target: string | undefined;
        targetHandle: string | undefined;
        type: string;
        color: string;
      }
    | undefined;
  setFilterType: (
    data:
      | {
          source: string | undefined;
          sourceHandle: string | undefined;
          target: string | undefined;
          targetHandle: string | undefined;
          type: string;
          color: string;
        }
      | undefined,
  ) => void;
  updateEdgesRunningByNodes: (ids: string[], running: boolean) => void;
  stopBuilding: () => void;
  buildController: AbortController;
  setBuildController: (controller: AbortController) => void;
  currentBuildingNodeId: string[] | undefined;
  setCurrentBuildingNodeId: (nodeIds: string[] | undefined) => void;
  clearEdgesRunningByNodes: () => Promise<void>;
  clearAndSetEdgesRunning: (nextIds?: string[]) => void;
  updateToolMode: (nodeId: string, toolMode: boolean) => void;
  helperLineEnabled: boolean;
  setHelperLineEnabled: (helperLineEnabled: boolean) => void;
  inspectionPanelVisible: boolean;
  setInspectionPanelVisible: (visible: boolean) => void;
  newChatOnPlayground: boolean;
  setNewChatOnPlayground: (newChat: boolean) => void;
  stopNodeId: string | undefined;
  setStopNodeId: (nodeId: string | undefined) => void;
};
