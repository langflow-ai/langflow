import { Background, ReactFlow, ReactFlowProvider } from "@xyflow/react";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import {
  FIT_VIEW_OPTIONS,
  MAX_ZOOM,
  MIN_ZOOM,
} from "@/components/core/canvasControlsComponent/fit-view-options";
import { VersionCanvasContext } from "@/contexts/versionCanvasContext";
import { edgeTypes, nodeTypes } from "@/pages/FlowPage/consts";
import { createVersionCanvasStore } from "@/stores/flowStore";
import type { AllNodeType, EdgeType, FlowGraph } from "@/types/flow";
import { MemoizedCanvasControls } from "../MemoizedComponents";
import { getEdgeAriaLabel } from "../utils/get-edge-aria-label";
import { getNodeAriaLabels } from "../utils/get-node-aria-label";

export const previewNodeProps = {
  selected: false,
  draggable: false,
  connectable: false,
  selectable: false,
  focusable: false,
  domAttributes: { inert: true },
};

export const previewEdgeProps = {
  selected: false,
  selectable: false,
  deletable: false,
  reconnectable: false,
  focusable: false,
};

export default function VersionPreviewCanvas({
  nodes,
  edges,
  showControls,
}: FlowGraph & { showControls: boolean }) {
  const { t } = useTranslation();
  const store = useMemo(
    () => createVersionCanvasStore(nodes, edges),
    [nodes, edges],
  );
  const labels = getNodeAriaLabels(nodes, t);
  return (
    <div className="absolute inset-0 bg-canvas">
      <VersionCanvasContext.Provider value={store}>
        <ReactFlowProvider>
          <ReactFlow<AllNodeType, EdgeType>
            id="version-preview"
            aria-label={t("flow.canvasLabel")}
            className="theme-attribution"
            defaultNodes={nodes.map((node, index) => ({
              ...node,
              ariaLabel: labels[index],
              ...previewNodeProps,
            }))}
            defaultEdges={edges.map((edge) => ({
              ...edge,
              ariaLabel: getEdgeAriaLabel(edge, store.getState().getNode, t),
              ...previewEdgeProps,
            }))}
            onNodesChange={store.getState().onNodesChange}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            deleteKeyCode={null}
            fitView
            fitViewOptions={FIT_VIEW_OPTIONS}
            minZoom={MIN_ZOOM}
            maxZoom={MAX_ZOOM}
            proOptions={{ hideAttribution: true }}
          >
            <div aria-hidden="true" className="contents">
              <Background id="version-preview-bg" size={2} gap={20} />
            </div>
            {showControls && (
              <MemoizedCanvasControls selectedNode={null} isReadOnly />
            )}
          </ReactFlow>
        </ReactFlowProvider>
      </VersionCanvasContext.Provider>
    </div>
  );
}
