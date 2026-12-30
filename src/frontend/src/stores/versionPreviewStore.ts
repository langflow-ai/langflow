import { create } from "zustand";
import type { AllNodeType, EdgeType, FlowGraph } from "../types/flow";

interface VersionPreviewState {
  /** The flow's own graph while the canvas shows an old version, or null. */
  draft: FlowGraph | null;
  previewNodes: AllNodeType[] | null;
  previewEdges: EdgeType[] | null;
  previewLabel: string | null;
  /** The version entry ID currently being previewed, or null for current draft. */
  previewId: string | null;
  /** Optional description of the previewed version. */
  previewDescription: string | null;
  /** True while the sidebar is fetching a version entry to display. */
  isPreviewLoading: boolean;
  setPreviewLoading: (loading: boolean) => void;
  setPreview: (
    nodes: AllNodeType[],
    edges: EdgeType[],
    label: string,
    id?: string | null,
    description?: string | null,
  ) => void;
  clearPreview: () => void;
}

const emptyPreviewSelection = {
  previewNodes: null,
  previewEdges: null,
  previewLabel: null,
  previewId: null,
  previewDescription: null,
  isPreviewLoading: false,
};

const useVersionPreviewStore = create<VersionPreviewState>((set) => ({
  draft: null,
  ...emptyPreviewSelection,
  setPreviewLoading: (loading) => set({ isPreviewLoading: loading }),
  setPreview: (nodes, edges, label, id = null, description = null) =>
    set({
      previewNodes: nodes,
      previewEdges: edges,
      previewLabel: label,
      previewId: id,
      previewDescription: description,
    }),
  clearPreview: () => set(emptyPreviewSelection),
}));

export default useVersionPreviewStore;
