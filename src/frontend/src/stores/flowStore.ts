import {
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  type EdgeChange,
  type Node,
  type NodeChange,
} from "@xyflow/react";
import { cloneDeep } from "lodash";
import { v5 as uuidv5 } from "uuid";
import { create } from "zustand";
import {
  blockedStopsExecution,
  checkCodeValidity,
  connectedFieldsByNode,
} from "@/CustomNodes/helpers/check-code-validity";
import { queryClient } from "@/contexts";
import {
  runFlowAGUI,
  runFlowHITL,
} from "@/controllers/API/agui/run-flow-bridge";
import { getGlobalVariablesQueryKey } from "@/controllers/API/helpers/global-variable-scope";
import { getSettledSuccessfulQueryData } from "@/controllers/API/helpers/query-cache";
import { ENABLE_INSPECTION_PANEL } from "@/customization/feature-flags";
import { track, trackFlowBuild } from "@/customization/utils/analytics";
import getUnavailableFields from "@/stores/globalVariablesStore/utils/get-unavailable-fields";
import type { GlobalVariable } from "@/types/global_variables";
import type { Message } from "@/types/messages";
import { nodeWithGroupValues, walkFlowNodes } from "@/utils/grouped-nodes";
import { clearLoadRefreshes } from "@/utils/load-refreshes";
import { brokenEdgeMessage } from "@/utils/utils";
import { BuildStatus, EventDeliveryType } from "../constants/enums";
import i18n from "../i18n";
import type { LogsLogType, VertexBuildTypeAPI } from "../types/api";
import type { ChatInputType, ChatOutputType } from "../types/chat";
import type {
  AllNodeType,
  EdgeType,
  NodeDataType,
  sourceHandleType,
  targetHandleType,
} from "../types/flow";
import type {
  ComponentsToUpdateType,
  FlowMutationOptions,
  FlowStoreType,
  VertexLayerElementType,
} from "../types/zustand/flow";
import {
  filterPlaceableSelection,
  TRIGGER_PLACEMENT_KEY,
} from "../utils/componentConstraints";
import {
  buildPositionDictionary,
  cleanEdges,
  connectionNeedsFieldMapping,
  getConnectedSubgraph,
  getHandleId,
  getNodeId,
  scapedJSONStringfy,
  scapeJSONParse,
  unselectAllNodesEdges,
  updateGroupRecursion,
  validateEdge,
  validateNodes,
} from "../utils/reactflowUtils";
import { getInputsAndOutputs } from "../utils/storeUtils";
import {
  withNodesTableRowIds,
  withNodeTableRowIds,
} from "../utils/table-row-ids";
import useAlertStore from "./alertStore";
import useAuthStore from "./authStore";
import { useDarkStore } from "./darkStore";
import { useFieldMappingStore } from "./fieldMappingStore";
import useFlowConflictStore from "./flowConflictStore";
import useFlowsManagerStore from "./flowsManagerStore";
import { useTweaksStore } from "./tweaksStore";
import { useTypesStore } from "./typesStore";
import { useUtilityStore } from "./utilityStore";

// Tracks in-progress node update operations (e.g. validateComponentCode calls).
// buildFlow awaits these so "Run" doesn't race against a pending "Update".
const pendingNodeUpdates = new Map<
  string,
  { promise: Promise<void>; resolve: () => void }
>();

export function registerNodeUpdate(nodeId: string): void {
  // If there's already a pending update for this node, leave it
  if (pendingNodeUpdates.has(nodeId)) return;
  let resolveRef: () => void;
  const promise = new Promise<void>((r) => {
    resolveRef = r;
  });
  pendingNodeUpdates.set(nodeId, { promise, resolve: resolveRef! });
}

export function completeNodeUpdate(nodeId: string): void {
  const entry = pendingNodeUpdates.get(nodeId);
  if (entry) {
    entry.resolve();
    pendingNodeUpdates.delete(nodeId);
  }
}

export async function waitForNodeUpdates(
  timeoutMs: number = 10_000,
): Promise<void> {
  if (pendingNodeUpdates.size === 0) return;
  const pendingIds = Array.from(pendingNodeUpdates.keys());
  const promises = Array.from(pendingNodeUpdates.values()).map(
    (e) => e.promise,
  );
  let timedOut = false;
  await Promise.race([
    Promise.all(promises),
    new Promise<void>((resolve) =>
      setTimeout(() => {
        timedOut = true;
        resolve();
      }, timeoutMs),
    ),
  ]);
  if (timedOut) {
    console.warn(
      `waitForNodeUpdates timed out after ${timeoutMs}ms. ` +
        `${pendingNodeUpdates.size} updates still pending: ${pendingIds.join(", ")}`,
    );
  }
}

// The sentence naming a retired component and its replacement, shared by the run preflight and
// the missing-fields alert.
function retiredComponentMessage(component: ComponentsToUpdateType): string {
  const templates = useTypesStore.getState().templates;
  const replacements = (component.replacement ?? []).map((ref) => {
    const type = ref.split(".").pop() ?? ref;
    return templates[type]?.display_name ?? type;
  });
  return i18n.t(
    replacements.length > 0
      ? "errors.retiredComponentWithReplacement"
      : "errors.retiredComponentWithoutReplacement",
    {
      component: component.display_name ?? component.id,
      version: component.retiredIn,
      replacement: replacements.join(", "),
    },
  );
}

// Tracks controllers for every build that has passed synchronous validation
// and not yet finished so stopBuilding() cancels overlapping builds too.
const activeBuildControllers = new Set<AbortController>();

// this is our useStore hook that we can use in our components to get parts of the store and call actions
const useFlowStore = create<FlowStoreType>((set, get) => ({
  playgroundPage: false,
  setPlaygroundPage: (playgroundPage) => {
    set({ playgroundPage });
  },
  positionDictionary: {},
  setPositionDictionary: (positionDictionary) => {
    set({ positionDictionary });
  },
  isPositionAvailable: (position: { x: number; y: number }) => {
    if (
      get().positionDictionary[position.x] &&
      get().positionDictionary[position.x] === position.y
    ) {
      return false;
    }
    return true;
  },
  fitViewNode: (nodeId) => {
    if (get().reactFlowInstance && get().nodes.find((n) => n.id === nodeId)) {
      get().reactFlowInstance?.fitView({ nodes: [{ id: nodeId }] });
    }
  },
  fitViewRequest: { id: 0 },
  // Fitting immediately would measure an incomplete graph, so this only records
  // the intent — the canvas performs the fit once every node has dimensions and
  // then runs `onFitted`. See `useFitViewWhenMeasured`.
  requestFitView: (onFitted) => {
    const superseded = get().fitViewRequest.onFitted;
    set((state) => ({
      fitViewRequest: { id: state.fitViewRequest.id + 1, onFitted },
    }));
    // A request replaced before it ran must not strand its caller: the welcome
    // overlay waits on this callback before it uncovers the canvas.
    superseded?.();
  },
  autoSaveFlow: undefined,
  componentsToUpdate: [],
  setComponentsToUpdate: (change) => {
    const newChange =
      typeof change === "function" ? change(get().componentsToUpdate) : change;
    set({ componentsToUpdate: newChange });
  },
  updateComponentsToUpdate: (nodes, edges = get().edges) => {
    const outdatedNodes: ComponentsToUpdateType[] = [];
    const templates = useTypesStore.getState().templates;
    const { allowCustomComponents, retiredComponents } =
      useUtilityStore.getState();
    const fieldsByEdges = new Map<
      EdgeType[],
      ReturnType<typeof connectedFieldsByNode>
    >();
    for (const context of walkFlowNodes(nodes, edges)) {
      const node = nodeWithGroupValues(context);
      let connectedFields: ReturnType<typeof connectedFieldsByNode> | undefined;
      if (context.edges !== undefined) {
        connectedFields = fieldsByEdges.get(context.edges);
        if (!connectedFields) {
          connectedFields = connectedFieldsByNode(context.edges);
          fieldsByEdges.set(context.edges, connectedFields);
        }
      }
      if (node.type === "genericNode") {
        const fields = connectedFields?.get(node.id);
        const codeValidity = checkCodeValidity(
          node.data,
          templates,
          allowCustomComponents,
          connectedFields && fields !== null
            ? (fields ?? new Set())
            : undefined,
          retiredComponents?.[node.data.type],
        );
        if (
          codeValidity &&
          (codeValidity.outdated ||
            codeValidity.blocked ||
            codeValidity.retired)
        )
          outdatedNodes.push({
            id: node.id,
            type: node.data.type,
            icon: node.data.node?.icon,
            display_name: node.data.node?.display_name,
            outdated: codeValidity.outdated,
            blocked: codeValidity.blocked,
            breakingChange: codeValidity.breakingChange,
            userEdited: codeValidity.userEdited,
            retired: codeValidity.retired,
            retiredIn: codeValidity.retiredIn,
            replacement: codeValidity.replacement,
          });
      }
    }
    set({ componentsToUpdate: outdatedNodes });
  },
  onFlowPage: false,
  setOnFlowPage: (FlowPage) => set({ onFlowPage: FlowPage }),
  flowState: undefined,
  flowBuildStatus: {},
  nodes: [],
  edges: [],
  isBuilding: false,
  awaitingInput: false,
  buildStartTime: null,
  buildDuration: null,
  buildingFlowId: null,
  buildingSessionId: null,
  stopBuilding: () => {
    get().buildController.abort();
    for (const controller of activeBuildControllers) {
      controller.abort();
    }
    activeBuildControllers.clear();
    get().updateEdgesRunningByNodes(
      get().nodes.map((n) => n.id),
      false,
    );
    set({ isBuilding: false });
    get().revertBuiltStatusFromBuilding();
    useAlertStore.getState().setErrorData({
      title: i18n.t("alerts.buildStopped"),
    });
  },
  isPending: true,
  setHasIO: (hasIO) => {
    set({ hasIO });
  },
  reactFlowInstance: null,
  lastCopiedSelection: null,
  flowPool: {},
  setInputs: (inputs) => {
    set({ inputs });
  },
  setOutputs: (outputs) => {
    set({ outputs });
  },
  inputs: [],
  outputs: [],
  hasIO: get()?.inputs?.length > 0 || get()?.outputs?.length > 0,
  setFlowPool: (flowPool) => {
    set({ flowPool });
  },
  updateToolMode: (nodeId: string, toolMode: boolean) => {
    get().setNode(nodeId, (node) => {
      const newNode = cloneDeep(node);
      if (newNode.type === "genericNode") {
        newNode.data.node!.tool_mode = toolMode;
      }
      return newNode;
    });
  },
  updateFreezeStatus: (nodeIds: string[], freeze: boolean) => {
    get().setNodes((oldNodes) => {
      const newNodes = cloneDeep(oldNodes);
      return newNodes.map((node) => {
        if (nodeIds.includes(node.id)) {
          (node.data as NodeDataType).node!.frozen = freeze;
        }
        return node;
      });
    });
  },
  addDataToFlowPool: (data: VertexBuildTypeAPI, nodeId: string) => {
    const prevPool = get().flowPool;
    const prevEntries = prevPool[nodeId];
    const newFlowPool = {
      ...prevPool,
      [nodeId]: prevEntries ? [...prevEntries, data] : [data],
    };
    get().setFlowPool(newFlowPool);
  },
  appendLogToFlowPool: (
    nodeId: string,
    outputName: string,
    log: LogsLogType,
  ) => {
    const prevPool = get().flowPool;
    const prevEntries = prevPool[nodeId];
    if (!prevEntries || prevEntries.length === 0) {
      const newEntry: VertexBuildTypeAPI = {
        id: nodeId,
        inactivated_vertices: null,
        next_vertices_ids: [],
        top_level_vertices: [],
        valid: true,
        data: {
          results: {},
          outputs: {},
          logs: { [outputName]: [log] },
          messages: [],
        },
        timestamp: new Date().toISOString(),
        params: null,
        messages: [],
        artifacts: null,
      };
      get().setFlowPool({ ...prevPool, [nodeId]: [newEntry] });
    } else {
      const latest = prevEntries[prevEntries.length - 1];
      const existingLogs: LogsLogType[] = latest.data.logs[outputName] ?? [];
      const updatedEntry: VertexBuildTypeAPI = {
        ...latest,
        data: {
          ...latest.data,
          logs: {
            ...latest.data.logs,
            [outputName]: [...existingLogs, log],
          },
        },
      };
      get().setFlowPool({
        ...prevPool,
        [nodeId]: [...prevEntries.slice(0, -1), updatedEntry],
      });
    }
  },
  getNodePosition: (nodeId: string) => {
    const node = get().nodes.find((node) => node.id === nodeId);
    return node?.position || { x: 0, y: 0 };
  },
  updateFlowPool: (
    nodeId: string,
    data: VertexBuildTypeAPI | ChatOutputType | ChatInputType,
    buildId?: string,
  ) => {
    const newFlowPool = cloneDeep({ ...get().flowPool });
    if (!newFlowPool[nodeId]) {
      return;
    } else {
      let index = newFlowPool[nodeId].length - 1;
      if (buildId) {
        index = newFlowPool[nodeId].findIndex((flow) => flow.id === buildId);
      }
      //check if the data is a flowpool object
      if ((data as VertexBuildTypeAPI).valid !== undefined) {
        newFlowPool[nodeId][index] = data as VertexBuildTypeAPI;
      }
      //update data results
      else {
        newFlowPool[nodeId][index].data.message = data as
          | ChatOutputType
          | ChatInputType;
      }
    }
    get().setFlowPool(newFlowPool);
  },
  CleanFlowPool: () => {
    get().setFlowPool({});
  },
  setPending: (isPending) => {
    set({ isPending });
  },
  userEditedSinceLoad: false,
  resetFlow: (flow) => {
    // Abandonment silences the stale token of a flow being walked away from. It
    // must not outlive that: reopening loads a current baseline, and leaving the
    // mark in place left the flow permanently unsaveable for the rest of the
    // session — edits made on returning to it were dropped, not just undetected.
    if (flow?.id) {
      useFlowConflictStore.getState().resumeFlow(flow.id);
      clearLoadRefreshes(flow.id);
    }
    const nodes = flow?.data?.nodes ?? [];
    const edges = flow?.data?.edges ?? [];
    const { edges: newEdges, brokenEdges } = cleanEdges(nodes, edges);

    if (brokenEdges.length > 0) {
      useAlertStore.getState().setErrorData({
        title: i18n.t("flow.brokenEdgesWarning"),
        list: brokenEdges.map((edge) => brokenEdgeMessage(edge)),
      });
    }
    const { inputs, outputs } = getInputsAndOutputs(nodes);
    get().updateComponentsToUpdate(nodes, newEdges);
    set({
      // A freshly loaded flow carries no edits of the user's, whatever hydration
      // does to the nodes on the way in.
      userEditedSinceLoad: false,
      dismissedNodes: JSON.parse(
        localStorage.getItem(`dismiss_${flow?.id}`) ?? "[]",
      ) as string[],
      dismissedNodesLegacy: JSON.parse(
        localStorage.getItem(`dismiss_legacy_${flow?.id}`) ?? "[]",
      ) as string[],
    });
    unselectAllNodesEdges(nodes, newEdges);
    if (flow?.id) {
      useTweaksStore.getState().initialSetup(nodes, flow?.id);
    }
    set({
      nodes,
      edges: newEdges,
      flowState: undefined,
      buildInfo: null,
      inputs,
      outputs,
      hasIO: inputs.length > 0 || outputs.length > 0,
      flowPool: {},
      currentFlow: flow,
      positionDictionary: {},
      rightClickedNodeId: null,
    });
    // Patch translatable fields if types are already loaded in the new language
    syncNodeTranslations();
  },
  setIsBuilding: (isBuilding) => {
    const current = get();
    set({
      isBuilding,
      // Reset buildStartTime and buildDuration when a new build begins
      buildStartTime:
        isBuilding && !current.isBuilding ? null : current.buildStartTime,
      buildDuration:
        isBuilding && !current.isBuilding ? null : current.buildDuration,
      // Clear building session when build ends
      buildingFlowId: !isBuilding ? null : current.buildingFlowId,
      buildingSessionId: !isBuilding ? null : current.buildingSessionId,
    });
  },
  setAwaitingInput: (awaitingInput) => {
    set({ awaitingInput });
  },
  setBuildStartTime: (time) => {
    set({ buildStartTime: time });
  },
  setBuildDuration: (duration) => {
    set({ buildDuration: duration });
  },
  setBuildingSession: (flowId, sessionId) => {
    set({ buildingFlowId: flowId, buildingSessionId: sessionId });
  },
  setFlowState: (flowState) => {
    const newFlowState =
      typeof flowState === "function" ? flowState(get().flowState) : flowState;

    if (newFlowState !== get().flowState) {
      set(() => ({
        flowState: newFlowState,
      }));
    }
  },
  setReactFlowInstance: (newState) => {
    set({ reactFlowInstance: newState });
  },
  onNodesChange: (changes: NodeChange<AllNodeType>[]) => {
    set({
      nodes: applyNodeChanges(changes, get().nodes),
    });
  },
  onEdgesChange: (changes: EdgeChange<EdgeType>[]) => {
    const newEdges = applyEdgeChanges(changes, get().edges);
    // Whether an update is breaking depends on the edges into each node. Selecting an edge
    // changes none of them, so it skips the recompute and the new array it would publish.
    if (!changes.every((change) => change.type === "select")) {
      get().updateComponentsToUpdate(get().nodes, newEdges);
    }
    set({
      edges: newEdges,
    });
  },
  setNodes: (change, options) => {
    // A table row that appears (a new component's default rows, a pasted
    // table, a refreshed value) gets its row id here; untouched tables keep
    // whatever they have.
    const newChange = withNodesTableRowIds(
      typeof change === "function" ? change(get().nodes) : change,
      get().nodes,
    );
    const { edges: newEdges } = cleanEdges(newChange, get().edges);
    const { inputs, outputs } = getInputsAndOutputs(newChange);
    get().updateComponentsToUpdate(newChange, newEdges);
    set({
      edges: newEdges,
      nodes: newChange,
      flowState: undefined,
      inputs,
      outputs,
      hasIO: inputs.length > 0 || outputs.length > 0,
    });
    get().updateCurrentFlow({ nodes: newChange, edges: newEdges });
    if (options?.autoSave !== false && get().autoSaveFlow) {
      get().autoSaveFlow!();
    }
  },
  setEdges: (change, options) => {
    const newChange =
      typeof change === "function" ? change(get().edges) : change;
    // Whether an update is breaking depends on the edges into each node.
    get().updateComponentsToUpdate(get().nodes, newChange);
    set({
      edges: newChange,
      flowState: undefined,
    });
    get().updateCurrentFlow({ edges: newChange });
    if (options?.autoSave !== false && get().autoSaveFlow) {
      get().autoSaveFlow!();
    }
  },
  setNodesAndEdges: (incomingNodes, edges, options) => {
    // Atomic single-render replace mirroring resetFlow (the F5 load path); a
    // split setNodes+setEdges draws loop/dynamic-handle edges only after refresh.
    const nodes = withNodesTableRowIds(incomingNodes, get().nodes);
    const { edges: newEdges } = cleanEdges(nodes, edges);
    const { inputs, outputs } = getInputsAndOutputs(nodes);
    get().updateComponentsToUpdate(nodes, newEdges);
    set({
      nodes,
      edges: newEdges,
      flowState: undefined,
      inputs,
      outputs,
      hasIO: inputs.length > 0 || outputs.length > 0,
    });
    get().updateCurrentFlow({ nodes, edges: newEdges });
    if (options?.autoSave !== false && get().autoSaveFlow) {
      get().autoSaveFlow!();
    }
  },
  setNode: (
    id: string,
    change: AllNodeType | ((oldState: AllNodeType) => AllNodeType),
    isUserChange: boolean = true,
    callback?: () => void,
    options?: FlowMutationOptions,
  ) => {
    if (!get().nodes.find((node) => node.id === id)) {
      throw new Error("Node not found");
    }

    const oldNode = get().nodes.find((node) => node.id === id)!;
    const newChange = withNodeTableRowIds(
      typeof change === "function" ? change(oldNode) : change,
      oldNode,
    );

    const newNodes = get().nodes.map((node) => {
      if (node.id === id) {
        if (isUserChange) {
          if ((node.data as NodeDataType).node?.frozen) {
            (newChange.data as NodeDataType).node!.frozen = false;
          }
        }
        return newChange;
      }
      return node;
    });

    const { edges: newEdges, brokenEdges } = cleanEdges(newNodes, get().edges);
    // Whether an update is breaking depends on the node's saved values.
    get().updateComponentsToUpdate(newNodes, newEdges);

    // An edit that reshapes a node's handles (e.g. disabling Human Input's fallback
    // with a wired branch) strands the downstream node; surface it like resetFlow does.
    if (brokenEdges.length > 0) {
      useAlertStore.getState().setErrorData({
        title: i18n.t("flow.brokenEdgesWarning"),
        list: brokenEdges.map((edge) => brokenEdgeMessage(edge)),
      });
    }

    set((state) => {
      if (callback) {
        // Defer the callback execution to ensure it runs after state updates are fully applied.
        queueMicrotask(callback);
      }
      return {
        ...state,
        nodes: newNodes,
        edges: newEdges,
      };
    });
    get().updateCurrentFlow({ nodes: newNodes, edges: newEdges });
    if (options?.autoSave !== false && get().autoSaveFlow) {
      get().autoSaveFlow!();
    }
  },
  getNode: (id: string) => {
    return get().nodes.find((node) => node.id === id);
  },
  deleteNode: (nodeId) => {
    const { filteredNodes, deletedNode } = get().nodes.reduce<{
      filteredNodes: AllNodeType[];
      deletedNode: AllNodeType | null;
    }>(
      (acc, node) => {
        const isMatch =
          typeof nodeId === "string"
            ? node.id === nodeId
            : nodeId.includes(node.id);

        if (isMatch) {
          acc.deletedNode = node;
        } else {
          acc.filteredNodes.push(node);
        }

        return acc;
      },
      { filteredNodes: [], deletedNode: null },
    );

    get().setNodes(filteredNodes);

    // Clear rightClickedNodeId if the deleted node was right-clicked
    const rightClickedNodeId = get().rightClickedNodeId;
    if (rightClickedNodeId && deletedNode) {
      const isRightClickedNodeDeleted =
        typeof nodeId === "string"
          ? nodeId === rightClickedNodeId
          : nodeId.includes(rightClickedNodeId);

      if (isRightClickedNodeDeleted) {
        set({ rightClickedNodeId: null });
      }
    }

    if (deletedNode) {
      track("Component Deleted", { componentType: deletedNode.data.type });
    }
  },
  deleteEdge: (edgeId) => {
    get().setEdges(
      get().edges.filter((edge) =>
        typeof edgeId === "string"
          ? edge.id !== edgeId
          : !edgeId.includes(edge.id),
      ),
    );
    track("Component Connection Deleted", { edgeId });
  },
  paste: (selection, position) => {
    if (get().currentFlow?.locked) return;
    // Collect IDs of nodes in the selection
    const selectedNodeIds = new Set(selection.nodes.map((node) => node.id));
    // Find existing edges in the flow that connect nodes within the selection
    const existingEdgesToCopy = get().edges.filter((edge) => {
      return (
        selectedNodeIds.has(edge.source) &&
        selectedNodeIds.has(edge.target) &&
        !selection.edges.some((selEdge) => selEdge.id === edge.id)
      );
    });
    // Add these edges to the selection's edges
    if (existingEdgesToCopy.length > 0) {
      selection.edges = selection.edges.concat(existingEdgesToCopy);
    }

    // Enforce placement constraints (singleton + mutual exclusivity) on paste so
    // they cannot be bypassed by copy/paste; surfacing the notice is the caller's job.
    const placeable = filterPlaceableSelection(selection, get().nodes);
    selection.nodes = placeable.nodes;
    selection.edges = placeable.edges;
    if (placeable.violations.length > 0) {
      const messages: string[] = [];
      if (placeable.violations.some((v) => v.type === TRIGGER_PLACEMENT_KEY)) {
        messages.push(i18n.t("triggers.palette.triggerNotPasted"));
      }
      if (
        placeable.violations.some(
          (v) => v.reason === "singleton" && v.type !== TRIGGER_PLACEMENT_KEY,
        )
      ) {
        messages.push(i18n.t("flow.duplicateComponentsNotPasted"));
      }
      if (placeable.violations.some((v) => v.reason === "exclusivity")) {
        messages.push(i18n.t("flow.exclusiveComponentsNotPasted"));
      }
      useAlertStore.getState().setNoticeData({ title: messages.join(" ") });
    }

    let minimumX = Infinity;
    let minimumY = Infinity;
    const idsMap = {};
    let newNodes: AllNodeType[] = get().nodes;
    let newEdges = get().edges;
    selection.nodes.forEach((node: Node) => {
      if (node.position.y < minimumY) {
        minimumY = node.position.y;
      }
      if (node.position.x < minimumX) {
        minimumX = node.position.x;
      }
    });

    const insidePosition = position.paneX
      ? { x: position.paneX + position.x, y: position.paneY! + position.y }
      : get().reactFlowInstance!.screenToFlowPosition({
          x: position.x,
          y: position.y,
        });

    let internalPostionDictionary = get().positionDictionary;
    if (Object.keys(internalPostionDictionary).length === 0) {
      internalPostionDictionary = buildPositionDictionary(get().nodes);
    }
    while (!get().isPositionAvailable(insidePosition)) {
      insidePosition.x += 10;
      insidePosition.y += 10;
    }
    internalPostionDictionary[insidePosition.x] = insidePosition.y;
    get().setPositionDictionary(internalPostionDictionary);

    const currentFlowId = useFlowsManagerStore.getState().currentFlowId;
    const scopedGlobalVariables = currentFlowId
      ? getSettledSuccessfulQueryData<GlobalVariable[]>(
          queryClient,
          getGlobalVariablesQueryKey({ flowId: currentFlowId }),
        )
      : undefined;
    const scopedUnavailableFields = scopedGlobalVariables
      ? getUnavailableFields(scopedGlobalVariables)
      : undefined;
    const scopedGlobalVariableEntries = scopedGlobalVariables?.map(
      (variable) => variable.name,
    );

    selection.nodes.forEach((node: AllNodeType) => {
      // Generate a unique node ID
      const newId = getNodeId(node.data.type);
      idsMap[node.id] = newId;

      // Create a new node object with the correct type
      const newNode = {
        id: newId,
        type: node.type as "genericNode" | "noteNode",
        position: {
          x: insidePosition.x + node.position!.x - minimumX,
          y: insidePosition.y + node.position!.y - minimumY,
        },
        data: {
          ...cloneDeep(node.data),
          id: newId,
        },
        // Preserve width and height for noteNodes (sticky notes)
        ...(node.width !== undefined && { width: node.width }),
        ...(node.height !== undefined && { height: node.height }),
      } as AllNodeType;

      updateGroupRecursion(
        newNode,
        selection.edges,
        scopedUnavailableFields,
        scopedGlobalVariableEntries,
      );

      // Add the new node to the list of nodes in state
      newNodes = newNodes
        .map((node) => ({ ...node, selected: false }))
        .concat({ ...newNode, selected: true });
    });
    get().setNodes(newNodes);

    selection.edges.forEach((edge: EdgeType) => {
      const source = idsMap[edge.source];
      const target = idsMap[edge.target];
      const sourceHandleObject: sourceHandleType = scapeJSONParse(
        edge.sourceHandle!,
      );
      const sourceHandle = scapedJSONStringfy({
        ...sourceHandleObject,
        id: source,
      });
      sourceHandleObject.id = source;

      const targetHandleObject: targetHandleType = scapeJSONParse(
        edge.targetHandle!,
      );
      const targetHandle = scapedJSONStringfy({
        ...targetHandleObject,
        id: target,
      });
      targetHandleObject.id = target;

      edge.data = {
        // Keep the rest of the edge's data, such as its field mapping.
        ...edge.data,
        sourceHandle: sourceHandleObject,
        targetHandle: targetHandleObject,
      };

      const id = getHandleId(source, sourceHandle, target, targetHandle);
      newEdges = addEdge(
        {
          source,
          target,
          sourceHandle,
          targetHandle,
          id,
          data: cloneDeep(edge.data),
          selected: false,
        },
        newEdges.map((edge) => ({ ...edge, selected: false })),
      );
    });
    get().setEdges(newEdges);
  },
  setLastCopiedSelection: (newSelection, isCrop = false) => {
    if (isCrop) {
      const nodesIdsSelected = newSelection!.nodes.map((node) => node.id);
      const edgesIdsSelected = newSelection!.edges.map((edge) => edge.id);

      nodesIdsSelected.forEach((id) => {
        get().deleteNode(id);
      });

      edgesIdsSelected.forEach((id) => {
        get().deleteEdge(id);
      });

      const newNodes = get().nodes.filter(
        (node) => !nodesIdsSelected.includes(node.id),
      );
      const newEdges = get().edges.filter(
        (edge) => !edgesIdsSelected.includes(edge.id),
      );

      set({ nodes: newNodes, edges: newEdges });
    }

    set({ lastCopiedSelection: newSelection });
  },
  cleanFlow: () => {
    set({
      nodes: [],
      edges: [],
      flowState: undefined,
      getFilterEdge: [],
    });
  },
  setFilterEdge: (newState) => {
    if (newState.length === 0) {
      set({ filterType: undefined });
    }
    set({ getFilterEdge: newState });
  },
  getFilterEdge: [],
  setFilterComponent: (newState) => {
    set({ getFilterComponent: newState });
  },
  getFilterComponent: "",
  rightClickedNodeId: null,
  setRightClickedNodeId: (nodeId) => {
    set({ rightClickedNodeId: nodeId });
  },
  onConnect: (connection, fieldMapping) => {
    const _dark = useDarkStore.getState().dark;

    // const inputTypes = INPUT_TYPES;
    // const outputTypes = OUTPUT_TYPES;

    // A connection that can carry only one field of its output waits for the
    // field picker. Canceling the picker adds no edge.
    if (!fieldMapping && connectionNeedsFieldMapping(connection, get().nodes)) {
      useFieldMappingStore
        .getState()
        .openFieldMapping({ mode: "create", connection });
      return;
    }

    let newEdges: EdgeType[] = [];
    get().setEdges((oldEdges) => {
      newEdges = addEdge(
        {
          ...connection,
          data: {
            targetHandle: scapeJSONParse(connection.targetHandle!),
            sourceHandle: scapeJSONParse(connection.sourceHandle!),
            ...(fieldMapping && { fieldMapping }),
          },
        },
        oldEdges,
      );

      return newEdges;
    });
  },
  unselectAll: () => {
    const newNodes = cloneDeep(get().nodes);
    newNodes.forEach((node) => {
      node.selected = false;
    });
    const { edges: newEdges } = cleanEdges(newNodes, get().edges);
    set({
      nodes: newNodes,
      edges: newEdges,
    });
  },
  pastBuildFlowParams: null,
  buildInfo: null,
  setBuildInfo: (buildInfo: { error?: string[]; success?: boolean } | null) => {
    set({ buildInfo });
  },
  buildFlow: async ({
    startNodeId,
    stopNodeId,
    input_value,
    files,
    silent,
    session,
    stream = true,
    eventDelivery = EventDeliveryType.STREAMING,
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
  }) => {
    // Running a flow whose save was refused executes a graph the server has already
    // moved past, and writes build results back into it — manufacturing new changes
    // on top of a conflict nobody has resolved yet. The exit has to come first.
    // None of this belongs on the shared playground: a visitor there is running
    // somebody else's published flow, has nothing to save and no dialog to be
    // sent to, so a staleness check could only refuse a run for no reason.
    // The dialog is never opened for the person: it is a decision they take, not
    // one taken for them, and a modal appearing unbidden over the canvas reads as
    // the application seizing control. The banner already stands while a conflict
    // is unresolved, and it is the thing that opens the dialog when clicked.
    const isEditor = !get().playgroundPage;
    const conflictState = useFlowConflictStore.getState();
    const conflictedFlowId = useFlowsManagerStore.getState().currentFlowId;
    if (isEditor && conflictState.conflict?.flowId === conflictedFlowId) {
      useAlertStore.getState().setNoticeData({
        title: i18n.t("multiEdit.notice.runBlocked"),
      });
      return;
    }

    // A save is not the only way to learn the flow moved on, and running a stale
    // one is worse than failing to save it: the result looks current and is not.
    if (isEditor && conflictedFlowId) {
      // Imported lazily: that module reaches back into this store, and a static import made a cycle.
      const { checkFlowVersion } = await import(
        "@/hooks/flows/use-check-flow-version"
      );
      const check = await checkFlowVersion(
        conflictedFlowId,
        useAuthStore.getState().userData?.id ?? null,
      );
      if (check.outcome === "conflict") {
        // Same rule as above: the run stops, the banner speaks, the dialog waits
        // to be asked for.
        useAlertStore.getState().setNoticeData({
          title: i18n.t("multiEdit.notice.runBlocked"),
        });
        return;
      }
      if (check.outcome === "adopted") {
        // Stop here rather than build on the graph we just swapped in. Running
        // would execute something the person has not seen, and starting a build
        // while the canvas is being replaced races the two against each other.
        useAlertStore.getState().setNoticeData({
          title: check.author
            ? i18n.t("multiEdit.notice.runAdopted", { name: check.author })
            : i18n.t("multiEdit.notice.runAdoptedUnknown"),
        });
        return;
      }
    }

    set({
      pastBuildFlowParams: {
        startNodeId,
        stopNodeId,
        input_value,
        files,
        silent,
        session,
        stream,
        eventDelivery,
      },
      buildInfo: null,
    });
    get().setIsBuilding(true);
    set({ flowBuildStatus: {} });
    const currentFlow = useFlowsManagerStore.getState().currentFlow;
    const setErrorData = useAlertStore.getState().setErrorData;

    const edges = get().edges;
    let errors: string[] = [];

    // Only validate upstream nodes/edges if startNodeId is provided
    let nodesToValidate = get().nodes;
    let edgesToValidate = edges;
    if (startNodeId) {
      const downstream = getConnectedSubgraph(
        startNodeId,
        get().nodes,
        edges,
        "downstream",
      );
      nodesToValidate = downstream.nodes;
      edgesToValidate = downstream.edges;
    } else if (stopNodeId) {
      get().setStopNodeId(stopNodeId);
      const upstream = getConnectedSubgraph(
        stopNodeId,
        get().nodes,
        edges,
        "upstream",
      );
      nodesToValidate = upstream.nodes;
      edgesToValidate = upstream.edges;
    }
    if (!stopNodeId) {
      get().setStopNodeId(undefined);
    }

    for (const edge of edgesToValidate) {
      const errorsEdge = validateEdge(edge, nodesToValidate, edgesToValidate);
      if (errorsEdge.length > 0) {
        errors.push(errorsEdge.join("\n"));
      }
    }
    const errorsObjs = validateNodes(nodesToValidate, edges);

    errors = errors.concat(errorsObjs.flatMap((obj) => obj.errors));
    if (errors.length > 0) {
      // The run stops here, before the preflight below, so this alert names the retired
      // components too. componentsToUpdate may be stale, so recompute it as the preflight does.
      let retiredMessages: string[] = [];
      if (!get().playgroundPage) {
        get().updateComponentsToUpdate(get().nodes);
        const validatedIds = new Set(nodesToValidate.map((node) => node.id));
        retiredMessages = get()
          .componentsToUpdate.filter(
            (component) => component.retired && validatedIds.has(component.id),
          )
          .map(retiredComponentMessage);
      }
      setErrorData({
        title: i18n.t("errors.missedFields"),
        list: [...errors, ...retiredMessages],
      });
      const ids = errorsObjs.flatMap((obj) => obj.id);
      get().updateBuildStatus(ids, BuildStatus.ERROR); // Set only the build status as error without adding info to the flow pool

      get().setIsBuilding(false);
      throw new Error("Invalid components");
    }

    // Register after synchronous validation so an overlapping invalid build
    // cannot replace an in-flight build's controller, while still covering
    // waitForNodeUpdates() before the first yield after setIsBuilding(true).
    const previousBuildController = get().buildController;
    const buildController = new AbortController();
    activeBuildControllers.add(buildController);
    get().setBuildController(buildController);

    try {
      // Wait for any in-progress component updates (e.g. user clicked "Update"
      // then immediately clicked "Run") before checking outdated state.
      await waitForNodeUpdates();
      if (buildController.signal.aborted) return;

      // Recalculate from current nodes.
      // Unknown code-bearing types always block in restricted mode; known drift only blocks when
      // the server-side trusted-code substitution policy is disabled.
      get().updateComponentsToUpdate(get().nodes);
      const {
        allowCustomComponents,
        substituteOutdatedComponentCode,
        blockedComponentTypes,
      } = useUtilityStore.getState();
      // A missing template is the normal state of a user-authored custom
      // component when those are allowed, so it only stops a run under
      // restricted mode or when the policy names this component.
      const stopsExecution = (component: { type?: string }) =>
        blockedStopsExecution(
          allowCustomComponents,
          blockedComponentTypes,
          component.type,
        );
      // A partial build only executes its own subgraph, so only that subgraph can
      // block it. componentsToUpdate stays whole-flow for the update banner.
      const validatedNodeIds = new Set(
        Array.from(walkFlowNodes(nodesToValidate), ({ node }) => node.id),
      );
      const componentsToPreflight = get().componentsToUpdate.filter(
        (component) => validatedNodeIds.has(component.id),
      );
      // A cold shareable Playground intentionally has no component-template registry, so it cannot
      // distinguish a known server component from an unknown custom type. Its public endpoint owns
      // that decision and sanitizes the stored graph before execution. Keep this client preflight
      // for editor runs, where the template registry is loaded and its classification is reliable.
      if (!get().playgroundPage && componentsToPreflight.length > 0) {
        // A missing template blocks the run either way. Outdated components are
        // only enforced in restricted mode, as before. A retired component fails
        // when the flow runs in every mode, whether or not its code is current.
        const blockedComponents = componentsToPreflight.filter(
          (component) => component.blocked && stopsExecution(component),
        );
        // A retired component has no update to take, so it is named with its replacement.
        const retiredComponents = componentsToPreflight.filter(
          (component) => component.retired,
        );
        const outdatedComponents =
          substituteOutdatedComponentCode || allowCustomComponents
            ? []
            : componentsToPreflight.filter(
                (component) => component.outdated && !component.retired,
              );
        const mustBlockBuild =
          blockedComponents.length > 0 ||
          outdatedComponents.length > 0 ||
          retiredComponents.length > 0;
        if (mustBlockBuild) {
          const errorList: string[] = [];

          if (blockedComponents.length > 0) {
            const names = blockedComponents
              .map((component) => component.display_name ?? component.id)
              .join(", ");
            errorList.push(
              allowCustomComponents
                ? `The following components are no longer available in the approved catalog: ${names}`
                : `The following custom components cannot run while custom components are disabled: ${names}`,
            );
          }

          if (outdatedComponents.length > 0) {
            errorList.push(
              `The following components are outdated and must be updated: ${outdatedComponents
                .map((component) => component.display_name ?? component.id)
                .join(", ")}`,
            );
          }

          errorList.push(...retiredComponents.map(retiredComponentMessage));

          const blockedTitle = allowCustomComponents
            ? "Components disabled by an administrator must be removed before building"
            : "Custom components are blocked while custom components are disabled";
          const outdatedTitle = i18n.t(
            outdatedComponents.length > 0
              ? "errors.outdatedComponents"
              : "errors.retiredComponents",
          );
          const outdatedBuildTitle = i18n.t(
            outdatedComponents.length > 0
              ? "errors.outdatedComponentsBeforeBuilding"
              : "errors.retiredComponentsBeforeBuilding",
          );

          setErrorData({
            title:
              blockedComponents.length > 0 ? blockedTitle : outdatedBuildTitle,
            list: errorList,
          });
          if (get().buildController === buildController) {
            get().setBuildController(previousBuildController);
          }
          get().setIsBuilding(false);
          throw new Error(
            blockedComponents.length > 0 ? blockedTitle : outdatedTitle,
          );
        }
      }

      // Playground runs are namespaced by visitor id so unsaved tweaks run as the user sees them.
      let buildingFlowId = currentFlow!.id;
      if (get().playgroundPage) {
        const authState = useAuthStore.getState();
        const authenticatedVisitorId =
          authState.isAuthenticated && authState.autoLogin === false
            ? authState.userData?.id
            : undefined;
        const visitorId =
          authenticatedVisitorId ?? useUtilityStore.getState().clientId;
        const principalType = authenticatedVisitorId ? "user" : "client";
        buildingFlowId = uuidv5(
          `${principalType}:${visitorId}_${currentFlow!.id}`,
          uuidv5.DNS,
        );
      }
      get().setBuildingSession(buildingFlowId, session ?? null);

      // Only the durable background path supports a mid-run pause/resume.
      const runArgs = {
        flowId: currentFlow!.id,
        message: input_value,
        threadId: session,
        startComponentId: startNodeId,
        stopComponentId: stopNodeId,
        flowData: { nodes: get().nodes, edges: get().edges },
        files,
        signal: buildController.signal,
        silent,
        onUserMessage,
      };
      const canSuspend = get().nodes.some((node) => {
        if (node.data?.type === "HumanInput") return true;
        const rows = node.data?.node?.template?.tools_metadata?.value;
        return (
          Array.isArray(rows) &&
          rows.some((row) => (row?.approval_actions?.length ?? 0) > 0)
        );
      });
      if (!canSuspend) {
        await runFlowAGUI(runArgs);
      } else if (!get().playgroundPage) {
        await runFlowHITL(runArgs);
      } else {
        // The shareable playground has no public background run. Only the signed-in owner
        // may use the authenticated one: a visitor's run would land in the owner's history.
        const refuse = () => {
          const message = i18n.t("humanInput.sharedPlaygroundUnsupported");
          get().setBuildInfo({ error: [message], success: false });
          get().setIsBuilding(false);
          // Not every playground chat renders buildInfo errors, so alert here too.
          useAlertStore.getState().setErrorData({ title: message });
        };
        const { isAuthenticated, userData } = useAuthStore.getState();
        const isOwner =
          isAuthenticated &&
          !!userData?.id &&
          userData.id === currentFlow?.user_id;
        if (!isOwner) {
          refuse();
        } else {
          try {
            await runFlowHITL({ ...runArgs, messageFlowId: buildingFlowId });
          } catch (error) {
            const status = (error as { response?: { status?: number } })
              ?.response?.status;
            if (status !== 401 && status !== 403 && status !== 404) throw error;
            refuse();
          }
        }
      }

      // Invalidate KB caches so a KnowledgeIngestion run surfaces updated stats on the
      // next read; cheap when no subscribers are mounted (queries refetch only if read).
      queryClient.invalidateQueries({ queryKey: ["useGetKnowledgeBases"] });
      queryClient.invalidateQueries({ queryKey: ["useGetIngestionRuns"] });
      queryClient.invalidateQueries({
        queryKey: ["useGetKnowledgeBaseChunks"],
      });

      // Mirror v1 build analytics: every attempt logs success/error. runFlowAGUI always
      // resolves and writes failures into buildInfo; a null buildInfo counts as success.
      const finalBuildInfo = get().buildInfo;
      const hasError = finalBuildInfo?.success === false;
      trackFlowBuild(currentFlow?.name ?? "Unknown", hasError, {
        flowId: currentFlow?.id,
        ...(hasError && finalBuildInfo?.error
          ? { error: finalBuildInfo.error }
          : {}),
      });
    } finally {
      activeBuildControllers.delete(buildController);
    }
  },
  getFlow: () => {
    return {
      nodes: get().nodes,
      edges: get().edges,
      viewport: get().reactFlowInstance?.getViewport()!,
    };
  },
  updateEdgesRunningByNodes: (ids: string[], running: boolean) => {
    const edges = get().edges;

    const newEdges = edges.map((edge) => {
      if (
        edge.data?.sourceHandle &&
        ids.includes(edge.data.sourceHandle.id ?? "") &&
        edge.data.sourceHandle.id !== get().stopNodeId
      ) {
        edge.animated = running;
        edge.className = running ? "running" : "";
      } else {
        edge.animated = false;
        edge.className = "not-running";
      }
      return edge;
    });
    set({ edges: newEdges });
  },
  clearEdgesRunningByNodes: async (): Promise<void> => {
    return new Promise<void>((resolve) => {
      const edges = get().edges;
      const newEdges = edges.map((edge) => {
        edge.animated = false;
        edge.className = "";
        return edge;
      });
      set({ edges: newEdges });
      resolve();
    });
  },
  clearAndSetEdgesRunning: (nextIds?: string[]) => {
    const edges = get().edges;
    const stopNodeId = get().stopNodeId;
    const nextIdSet = nextIds ? new Set(nextIds) : null;

    const newEdges = edges.map((edge) => {
      const sourceId = edge.data?.sourceHandle?.id ?? "";
      if (nextIdSet && nextIdSet.has(sourceId) && sourceId !== stopNodeId) {
        return { ...edge, animated: true, className: "running" };
      }
      return { ...edge, animated: false, className: "" };
    });
    set({ edges: newEdges });
  },
  updateVerticesBuild: (
    vertices: {
      verticesIds: string[];
      verticesLayers: VertexLayerElementType[][];
      runId?: string;
      verticesToRun: string[];
    } | null,
  ) => {
    set({ verticesBuild: vertices });
  },
  verticesBuild: null,
  addToVerticesBuild: (vertices: string[]) => {
    const verticesBuild = get().verticesBuild;
    if (!verticesBuild) return;
    set({
      verticesBuild: {
        ...verticesBuild,
        verticesIds: [...verticesBuild.verticesIds, ...vertices],
      },
    });
  },
  removeFromVerticesBuild: (vertices: string[]) => {
    const verticesBuild = get().verticesBuild;
    if (!verticesBuild) return;
    set({
      verticesBuild: {
        ...verticesBuild,
        // remove the vertices from the list of vertices ids
        // that are going to be built
        verticesIds: get().verticesBuild!.verticesIds.filter(
          // keep the vertices that are not in the list of vertices to remove
          (vertex) => !vertices.includes(vertex),
        ),
      },
    });
  },
  updateBuildStatus: (
    nodeIdList: string[],
    status: BuildStatus,
    branchSkip?: { skippedBy: string; takenOutputs: string[] },
  ) => {
    const newFlowBuildStatus = { ...get().flowBuildStatus };
    nodeIdList.forEach((id) => {
      newFlowBuildStatus[id] = branchSkip
        ? { status, ...branchSkip }
        : { status };
      if (status == BuildStatus.BUILT) {
        const timestamp_string = new Date(Date.now()).toLocaleString();
        newFlowBuildStatus[id].timestamp = timestamp_string;
      }
    });
    set({ flowBuildStatus: newFlowBuildStatus });
  },
  revertBuiltStatusFromBuilding: () => {
    const newFlowBuildStatus = { ...get().flowBuildStatus };
    Object.keys(newFlowBuildStatus).forEach((id) => {
      if (newFlowBuildStatus[id].status === BuildStatus.BUILDING) {
        newFlowBuildStatus[id].status = BuildStatus.BUILT;
      }
    });
    set({ flowBuildStatus: newFlowBuildStatus });
  },
  currentFlow: undefined,
  setCurrentFlow: (flow) => {
    set({ currentFlow: flow });
  },
  updateCurrentFlow: ({ nodes, edges }) => {
    set({
      currentFlow: {
        ...get().currentFlow!,
        data: {
          nodes: nodes ?? get().currentFlow?.data?.nodes ?? [],
          edges: edges ?? get().currentFlow?.data?.edges ?? [],
          viewport: get().currentFlow?.data?.viewport ?? {
            x: 0,
            y: 0,
            zoom: 1,
          },
        },
      },
    });
  },
  buildController: new AbortController(),
  setBuildController: (controller) => {
    set({ buildController: controller });
  },
  handleDragging: undefined,
  setHandleDragging: (handleDragging) => {
    set({ handleDragging });
  },

  filterType: undefined,
  setFilterType: (filterType) => {
    set({ filterType });
  },
  currentBuildingNodeId: undefined,
  setCurrentBuildingNodeId: (nodeIds) => {
    set({ currentBuildingNodeId: nodeIds });
  },
  resetFlowState: () => {
    activeBuildControllers.clear();
    set({
      nodes: [],
      edges: [],
      flowState: undefined,
      hasIO: false,
      inputs: [],
      outputs: [],
      flowPool: {},
      currentFlow: undefined,
      reactFlowInstance: null,
      lastCopiedSelection: null,
      verticesBuild: null,
      flowBuildStatus: {},
      buildInfo: null,
      isBuilding: false,
      isPending: true,
      positionDictionary: {},
      componentsToUpdate: [],
      rightClickedNodeId: null,
    });
  },
  dismissedNodes: [],
  addDismissedNodes: (dismissedNodes: string[]) => {
    const newDismissedNodes = Array.from(
      new Set([...get().dismissedNodes, ...dismissedNodes]),
    );
    localStorage.setItem(
      `dismiss_${get().currentFlow?.id}`,
      JSON.stringify(newDismissedNodes),
    );
    set({ dismissedNodes: newDismissedNodes });
  },
  removeDismissedNodes: (dismissedNodes: string[]) => {
    const newDismissedNodes = get().dismissedNodes.filter(
      (node) => !dismissedNodes.includes(node),
    );
    localStorage.setItem(
      `dismiss_${get().currentFlow?.id}`,
      JSON.stringify(newDismissedNodes),
    );
    set({ dismissedNodes: newDismissedNodes });
  },
  dismissedNodesLegacy: [],
  addDismissedNodesLegacy: (dismissedNodes: string[]) => {
    const newDismissedNodes = Array.from(
      new Set([...get().dismissedNodesLegacy, ...dismissedNodes]),
    );
    localStorage.setItem(
      `dismiss_legacy_${get().currentFlow?.id}`,
      JSON.stringify(newDismissedNodes),
    );
    set({ dismissedNodesLegacy: newDismissedNodes });
  },
  helperLineEnabled: false,
  setHelperLineEnabled: (helperLineEnabled: boolean) => {
    set({ helperLineEnabled });
  },
  inspectionPanelVisible: ENABLE_INSPECTION_PANEL
    ? localStorage.getItem("inspectionPanelVisible") === "true"
    : false,
  setInspectionPanelVisible: (visible: boolean) => {
    if (!ENABLE_INSPECTION_PANEL) return;
    localStorage.setItem("inspectionPanelVisible", String(visible));
    set({ inspectionPanelVisible: visible });
  },
  setNewChatOnPlayground: (newChat: boolean) => {
    set({ newChatOnPlayground: newChat });
  },
  newChatOnPlayground: false,
  stopNodeId: undefined,
  setStopNodeId: (nodeId: string | undefined) => {
    set({ stopNodeId: nodeId });
  },
}));

export function recomputeComponentsToUpdateIfNeeded(): void {
  const { nodes, updateComponentsToUpdate } = useFlowStore.getState();
  if (nodes.length > 0) {
    updateComponentsToUpdate(nodes);
  }
}

/** Normalize a component key: strip spaces, lowercase. Mirrors backend normalize_component_key(). */
function normalizeComponentKey(name: string): string {
  return name.replace(/\s+/g, "").toLowerCase();
}

export function syncNodeTranslations(): void {
  const { nodes } = useFlowStore.getState();
  if (nodes.length === 0) return;

  const {
    data: typesData,
    types,
    templates,
    componentDisplayNames,
  } = useTypesStore.getState();

  // Build normalized lookup: normalize(registryKey) → registryKey
  // This lets us find "Prompt Template" in the registry when nodeType is "PromptTemplate".
  const normalizedToRegistryKey: Record<string, string> = {};
  for (const category of Object.values(typesData)) {
    for (const registryKey of Object.keys(
      category as Record<string, unknown>,
    )) {
      normalizedToRegistryKey[normalizeComponentKey(registryKey)] = registryKey;
    }
  }

  let _noteIndex = 0;
  const updatedNodes = nodes.map((node) => {
    const nodeType = node.data.type;

    // Skip note nodes — translations are handled by useGetNoteTranslationsQuery
    if (node.type === "noteNode") {
      _noteIndex += 1;
      return node;
    }

    // Resolve category: try exact match first, then normalized match
    const category =
      types[nodeType] ??
      types[normalizedToRegistryKey[normalizeComponentKey(nodeType)] ?? ""];

    // Resolve registry key: exact match first, then normalized match
    const registryKey =
      typesData[category]?.[nodeType] !== undefined
        ? nodeType
        : (normalizedToRegistryKey[normalizeComponentKey(nodeType)] ??
          nodeType);

    // Resolve definition: normal path first, then templates which has legacy aliases
    // pre-resolved (e.g. "Prompt" -> Prompt Template, "parser" -> ParserComponent).
    const freshDef =
      category && typesData[category]?.[registryKey]
        ? typesData[category][registryKey]
        : templates[nodeType];

    if (!freshDef) return node;

    // display_name/description are translated only when the saved value is a known
    // default in the translations set for this type; user-customized values stay.
    const normKey = normalizeComponentKey(nodeType);
    const knownNames = componentDisplayNames[normKey]?.display_name ?? [];
    const knownDescs = componentDisplayNames[normKey]?.description ?? [];
    const shouldTranslateName = knownNames.includes(
      node.data.node!.display_name,
    );
    const shouldTranslateDesc = knownDescs.includes(
      node.data.node!.description,
    );

    // Update field display_names/info/placeholders only when the saved value matches
    // a known locale translation; anything else is user-customized and kept as-is.
    const updatedTemplate = { ...node.data.node!.template };
    const knownFields = componentDisplayNames[normKey]?.fields ?? {};
    for (const fieldName of Object.keys(updatedTemplate)) {
      const freshField = freshDef.template?.[fieldName];
      if (freshField?.display_name !== undefined) {
        const currentDisplayName = updatedTemplate[fieldName]?.display_name;
        const knownFieldDisplayNames =
          knownFields[fieldName]?.display_name ?? [];
        const isKnownTranslation =
          knownFieldDisplayNames.length === 0 ||
          knownFieldDisplayNames.includes(currentDisplayName!);
        if (isKnownTranslation) {
          updatedTemplate[fieldName] = {
            ...updatedTemplate[fieldName],
            display_name: freshField.display_name,
            ...(freshField.info !== undefined && { info: freshField.info }),
            ...(freshField.placeholder !== undefined && {
              placeholder: freshField.placeholder,
            }),
          };
        }
      }
      // Option labels are never edited by the user, so they always follow the
      // language; English sends none, which drops the old language's labels.
      if (
        freshField?.option_labels !== undefined ||
        updatedTemplate[fieldName]?.option_labels !== undefined
      ) {
        updatedTemplate[fieldName] = {
          ...updatedTemplate[fieldName],
          option_labels: freshField?.option_labels,
        };
      }
    }

    // Update output display_names and info
    const updatedOutputs = node.data.node!.outputs?.map((output, i) => {
      const freshOut = freshDef.outputs?.[i];
      return freshOut
        ? {
            ...output,
            ...(freshOut.display_name !== undefined && {
              display_name: freshOut.display_name,
            }),
            ...(freshOut.info !== undefined && { info: freshOut.info }),
          }
        : output;
    });

    return {
      ...node,
      data: {
        ...node.data,
        node: {
          ...node.data.node!,
          ...(shouldTranslateName && { display_name: freshDef.display_name }),
          ...(shouldTranslateDesc && { description: freshDef.description }),
          template: updatedTemplate,
          ...(updatedOutputs && { outputs: updatedOutputs }),
        },
      },
    };
  });

  useFlowStore.setState({ nodes: updatedNodes });
}

/**
 * Apply translated note node descriptions to the canvas.
 * Called from NoteNode when note_translations endpoint data arrives.
 * translations is a map of node_id → translated markdown text.
 */
export function syncNoteTranslations(
  translations: Record<string, string>,
): void {
  const { nodes } = useFlowStore.getState();
  const updatedNodes = nodes.map((node) => {
    if (node.type !== "noteNode") return node;
    const translated = translations[node.id];
    if (!translated) return node;
    return {
      ...node,
      data: {
        ...node.data,
        node: { ...node.data.node!, description: translated },
      },
    };
  });
  useFlowStore.setState({ nodes: updatedNodes });
}

// Playwright helpers flush autosave through this hook. Only dev and the Playwright CI build set it.
if (import.meta.env.DEV || import.meta.env.PW_FRONTEND_BUILD) {
  (
    window as unknown as { __LANGFLOW_FLOW_STORE__?: typeof useFlowStore }
  ).__LANGFLOW_FLOW_STORE__ = useFlowStore;
}

export default useFlowStore;
