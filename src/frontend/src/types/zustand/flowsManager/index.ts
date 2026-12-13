import type { FlowGraph, FlowType } from "../../flow";

export type FlowsManagerStoreType = {
  autoSaving: boolean;
  setAutoSaving: (autoSaving: boolean) => void;
  getFlowById: (id: string) => FlowType | undefined;
  flows: Array<FlowType> | undefined;
  setFlows: (flows: FlowType[]) => void;
  currentFlow: FlowType | undefined;
  flowBeforeHeaderRefresh?: FlowType;
  /**
   * Replaces the open flow's saved copy and its flows entry together, and leaves the canvas alone.
   * setFlows rebuilds the saved copy from that entry, so an entry left on an older version brings it back.
   */
  setSavedFlow: (flow: FlowType) => void;
  clearHistory: (flowId: string) => void;
  /**
   * Puts every undo and redo step of flowId through apply, so undoing past a write this client made
   * outside the canvas does not write the old graph back.
   */
  rewriteHistory: (
    flowId: string,
    apply: (graph: FlowGraph) => FlowGraph,
  ) => void;
  currentFlowId: string;
  saveLoading: boolean;
  setSaveLoading: (saveLoading: boolean) => void;
  isLoading: boolean;
  setIsLoading: (isLoading: boolean) => void;
  undo: () => void;
  redo: () => void;
  takeSnapshot: () => void;
  examples: Array<FlowType>;
  setExamples: (examples: FlowType[]) => void;
  setCurrentFlow: (flow?: FlowType) => void;
  setSearchFlowsComponents: (search: string) => void;
  searchFlowsComponents: string;
  selectedFlowsComponentsCards: string[];
  setSelectedFlowsComponentsCards: (selected: string[]) => void;
  autoSavingInterval: number;
  setAutoSavingInterval: (autoSavingInterval: number) => void;
  healthCheckMaxRetries: number;
  setHealthCheckMaxRetries: (healthCheckMaxRetries: number) => void;
  IOModalOpen: boolean;
  setIOModalOpen: (IOModalOpen: boolean) => void;
  resetStore: () => void;
};

export type UseUndoRedoOptions = {
  maxHistorySize: number;
  enableShortcuts: boolean;
};
