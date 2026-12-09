import {
  type Connection,
  type Edge,
  type NodeChange,
  type OnNodeDrag,
  type OnSelectionChangeParams,
  ReactFlow,
  reconnectEdge,
  type SelectionDragHandler,
} from "@xyflow/react";
import _, { cloneDeep } from "lodash";
import {
  type KeyboardEvent,
  type MouseEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { useTranslation } from "react-i18next";
import { useShallow } from "zustand/react/shallow";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import {
  FIT_VIEW_OPTIONS,
  MAX_ZOOM,
  MIN_ZOOM,
} from "@/components/core/canvasControlsComponent/fit-view-options";
import FieldMappingDialog from "@/components/core/fieldMapping/FieldMappingDialog";
import { fieldMappingAfterReconnect } from "@/components/core/fieldMapping/resolve-field-mapping";
import { FlowBuilderWelcomeMount } from "@/components/core/flowBuilderWelcome/flow-builder-welcome-mount";
import {
  ConflictBanner,
  ConflictCanvasFrame,
} from "@/components/core/flowConflict/ConflictBanner";
import DuplicateFlowModal from "@/components/core/flowConflict/DuplicateFlowModal";
import RestoreDraftBanner from "@/components/core/flowConflict/RestoreDraftBanner";
import FlowToolbar from "@/components/core/flowToolbarComponent";
import {
  NOTE_NODE_MIN_HEIGHT,
  NOTE_NODE_MIN_WIDTH,
} from "@/constants/constants";
import { useIsFlowReadOnly } from "@/contexts/permissionsContext";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import { useGetBuildsQuery } from "@/controllers/API/queries/_builds";
import CustomLoader from "@/customization/components/custom-loader";
import { track } from "@/customization/utils/analytics";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import useAutoSaveFlow from "@/hooks/flows/use-autosave-flow";
import { useFlowEvents } from "@/hooks/flows/use-flow-events";
import useUploadFlow from "@/hooks/flows/use-upload-flow";
import { useAddComponent } from "@/hooks/use-add-component";
import InspectionPanel from "@/pages/FlowPage/components/InspectionPanel";
import useAssistantManagerStore from "@/stores/assistantManagerStore";
import useFlowBuilderWelcomeStore from "@/stores/flowBuilderWelcomeStore";
import { nodeColorsName } from "@/utils/styleUtils";
import { isSupportedNodeTypes } from "@/utils/utils";
import ExportModal from "../../../../modals/exportModal";
import useAlertStore from "../../../../stores/alertStore";
import { useFieldMappingStore } from "../../../../stores/fieldMappingStore";
import useFlowStore from "../../../../stores/flowStore";
import useFlowsManagerStore from "../../../../stores/flowsManagerStore";
import { useShortcutsStore } from "../../../../stores/shortcuts";
import { useTypesStore } from "../../../../stores/typesStore";
import useVersionPreviewStore from "../../../../stores/versionPreviewStore";
import type { APIClassType } from "../../../../types/api";
import type {
  AllNodeType,
  EdgeType,
  FlowType,
  NoteNodeType,
} from "../../../../types/flow";
import {
  connectionNeedsFieldMapping,
  generateFlow,
  generateNodeFromFlow,
  getNodeId,
  isValidConnection,
  scapeJSONParse,
  updateIds,
  validateSelection,
} from "../../../../utils/reactflowUtils";
import { edgeTypes, nodeTypes } from "../../consts";
import ConnectionLineComponent from "../ConnectionLineComponent";
import FlowBuildingComponent from "../flowBuildingComponent";
import SelectionMenu from "../SelectionMenuComponent";
import UpdateAllComponents from "../UpdateAllComponents";
import { CanvasBadge } from "./components/CanvasBanner";
import HelperLines from "./components/helper-lines";
import VersionPreviewOverlay from "./components/VersionPreviewOverlay";
import {
  getHelperLines,
  getSnapPosition,
  type HelperLinesState,
} from "./helpers/helper-lines";
import { useFitViewWhenMeasured } from "./hooks/use-fit-view-when-measured";
import { useKeyboardMovePersistence } from "./hooks/use-keyboard-move-persistence";
import { useCanvasDragSelectFix } from "./hooks/useCanvasDragSelectFix";
import { usePresentationalEdgeSvgs } from "./hooks/usePresentationalEdgeSvgs";
import {
  MemoizedBackground,
  MemoizedCanvasControls,
  MemoizedSidebarTrigger,
} from "./MemoizedComponents";
import { computeNoteScreenPosition } from "./utils/compute-note-position";
import { getEdgeAriaLabel } from "./utils/get-edge-aria-label";
import { getNodeAriaLabels } from "./utils/get-node-aria-label";
import getRandomName from "./utils/get-random-name";
import isEventFromOutsideElement from "./utils/is-event-from-outside-element";
import isWrappedWithClass from "./utils/is-wrapped-with-class";

export default function Page({
  view,
  setIsLoading,
}: {
  view?: boolean;
  setIsLoading: (isLoading: boolean) => void;
}): JSX.Element {
  const { t } = useTranslation();
  const uploadFlow = useUploadFlow();
  const autoSaveFlow = useAutoSaveFlow();

  const types = useTypesStore((state) => state.types);
  const templates = useTypesStore((state) => state.templates);
  const setFilterEdge = useFlowStore((state) => state.setFilterEdge);
  const setFilterComponent = useFlowStore((state) => state.setFilterComponent);
  const reactFlowWrapper = useRef<HTMLDivElement>(null);
  // True between onNodeDragStart and onNodeDragStop — lets the keyboard-move
  // wrapper tell pointer-drag position changes apart from arrow-key ones.
  const isPointerDragRef = useRef(false);
  const setPositionDictionary = useFlowStore(
    (state) => state.setPositionDictionary,
  );
  const reactFlowInstance = useFlowStore((state) => state.reactFlowInstance);
  const setReactFlowInstance = useFlowStore(
    (state) => state.setReactFlowInstance,
  );
  const nodes = useFlowStore((state) => state.nodes);
  const edges = useFlowStore((state) => state.edges);
  const isEmptyFlow = useRef(nodes.length === 0);

  const nodesWithAriaLabel = useMemo(() => {
    // Labels are derived from the whole list at once: same-type nodes would
    // otherwise share an accessible name, which role="application" forbids.
    const ariaLabels = getNodeAriaLabels(nodes, t);
    return nodes.map((node, index) => ({
      ...node,
      ariaLabel: ariaLabels[index],
      // Nodes are tabbable, so a plain "group" (ReactFlow's fallback)
      // fails IBM element_tabbable_role_valid — but every widget role with
      // presentational children (button, option, ...) fails
      // aria_descendant_valid instead, because nodes contain interactive
      // handles and fields. "application" is the ARIA role for a composite
      // canvas widget with its own keyboard model (arrow keys move the
      // node), permits interactive descendants, and scans clean.
      ariaRole: "application" as const,
    }));
  }, [nodes, t]);

  const getNode = useFlowStore((state) => state.getNode);
  // ReactFlow's built-in screen-reader strings (node/edge instructions via
  // aria-describedby, and the assertive live region that announces arrow-key
  // moves) are hard-coded English in @xyflow/system. Everything else the
  // canvas announces is translated, so these must be too.
  const ariaLabelConfig = useMemo(
    () => ({
      "node.a11yDescription.default": t("flow.a11y.nodeInstructions"),
      "node.a11yDescription.ariaLiveMessage": ({
        direction,
        x,
        y,
      }: {
        direction: string;
        x: number;
        y: number;
      }) =>
        t("flow.a11y.nodeMoved", {
          direction: t(`flow.a11y.direction.${direction}`),
          x,
          y,
        }),
      "edge.a11yDescription.default": t("flow.a11y.edgeInstructions"),
    }),
    [t],
  );

  const edgesWithAriaLabel = useMemo(
    () =>
      edges.map((edge) => ({
        ...edge,
        ariaLabel: getEdgeAriaLabel(edge, getNode, t),
        // Same widget-role requirement as nodes; the edge wrapper is a
        // tabbable <g> whose ReactFlow fallback role is "group".
        ariaRole: "button" as const,
      })),
    [edges, getNode, t],
  );

  const previewLabel = useVersionPreviewStore((s) => s.previewLabel);
  const isPreviewActive = previewLabel !== null;
  const isWelcomeOpen = useFlowBuilderWelcomeStore((state) => state.isOpen);
  const onNodesChange = useFlowStore((state) => state.onNodesChange);
  const onEdgesChange = useFlowStore((state) => state.onEdgesChange);
  const setNodes = useFlowStore((state) => state.setNodes);
  const setEdges = useFlowStore((state) => state.setEdges);
  const deleteNode = useFlowStore((state) => state.deleteNode);
  const deleteEdge = useFlowStore((state) => state.deleteEdge);
  const undo = useFlowsManagerStore((state) => state.undo);
  const redo = useFlowsManagerStore((state) => state.redo);
  const takeSnapshot = useFlowsManagerStore((state) => state.takeSnapshot);
  const paste = useFlowStore((state) => state.paste);
  const lastCopiedSelection = useFlowStore(
    (state) => state.lastCopiedSelection,
  );
  const setLastCopiedSelection = useFlowStore(
    (state) => state.setLastCopiedSelection,
  );
  const onConnect = useFlowStore((state) => state.onConnect);
  const openFieldMapping = useFieldMappingStore(
    (state) => state.openFieldMapping,
  );
  const setRightClickedNodeId = useFlowStore(
    (state) => state.setRightClickedNodeId,
  );
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const updateCurrentFlow = useFlowStore((state) => state.updateCurrentFlow);
  const [selectionMenuVisible, setSelectionMenuVisible] = useState(false);
  const [openExportModal, setOpenExportModal] = useState(false);
  const edgeUpdateSuccessful = useRef(true);

  const isLocked = useFlowStore(
    useShallow((state) => state.currentFlow?.locked),
  );
  const currentFlowResourceId = useFlowStore((state) => state.currentFlow?.id);

  const position = useRef({ x: 0, y: 0 });
  const [lastSelection, setLastSelection] =
    useState<OnSelectionChangeParams | null>(null);
  const currentFlowId = useFlowsManagerStore((state) => state.currentFlowId);
  const isPermissionReadOnly = useIsFlowReadOnly(currentFlowResourceId);

  const { isAgentWorking, events, lastSettledAt, clearEvents } = useFlowEvents(
    currentFlowId || undefined,
  );
  const isAssistantProcessing = useAssistantManagerStore(
    (state) => state.isAssistantProcessing,
  );
  const effectiveLocked =
    isLocked || isPermissionReadOnly || isAgentWorking || isAssistantProcessing;

  // Keep banner mounted during exit animation, preserve last text
  const [bannerVisible, setBannerVisible] = useState(false);
  const bannerVisibleRef = useRef(false);
  const [bannerExiting, setBannerExiting] = useState(false);
  const [bannerText, setBannerText] = useState(
    "Agent is working on this flow...",
  );

  // Update banner text while active (not during exit)
  useEffect(() => {
    if (isAgentWorking && events.length > 0) {
      const last = events[events.length - 1];
      if (last.summary) {
        setBannerText(`Agent: ${last.summary}`);
      }
    }
  }, [isAgentWorking, events]);

  useEffect(() => {
    if (isAgentWorking) {
      setBannerExiting(false);
      setBannerVisible(true);
      bannerVisibleRef.current = true;
    } else if (bannerVisibleRef.current) {
      // bannerText is already frozen - don't update it during exit
      setBannerExiting(true);
      const timer = setTimeout(() => {
        setBannerVisible(false);
        bannerVisibleRef.current = false;
        setBannerExiting(false);
        setBannerText("Agent is working on this flow...");
      }, 350);
      return () => clearTimeout(timer);
    }
  }, [isAgentWorking]);
  const applyFlowToCanvas = useApplyFlowToCanvas();
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const prevSettledRef = useRef<number | null>(null);

  const eventsRef = useRef(events);
  eventsRef.current = events;

  useEffect(() => {
    if (
      lastSettledAt &&
      lastSettledAt !== prevSettledRef.current &&
      currentFlowId
    ) {
      prevSettledRef.current = lastSettledAt;
      const targetFlowId = currentFlowId;

      // Capture events before clearing
      const settleEvents = [...eventsRef.current];
      clearEvents();

      const controller = new AbortController();

      api
        .get<FlowType>(`${getURL("FLOWS")}/${targetFlowId}`, {
          signal: controller.signal,
        })
        .then((response) => {
          // Verify we're still on the same flow
          if (useFlowsManagerStore.getState().currentFlowId !== targetFlowId) {
            return;
          }

          // A settle refresh is a background sync of a canvas the user is
          // already working in, so it reloads the graph without re-framing it.
          applyFlowToCanvas(response.data, { fitView: false });

          const nonSettleEvents = settleEvents.filter(
            (e) => e.type !== "flow_settled",
          );
          if (nonSettleEvents.length > 0) {
            const counts: Record<string, number> = {};
            for (const e of nonSettleEvents) {
              const key =
                {
                  component_added: "added",
                  component_removed: "removed",
                  component_configured: "configured",
                  connection_added: "connected",
                  connection_removed: "disconnected",
                  flow_updated: "updated",
                }[e.type] || "changed";
              counts[key] = (counts[key] || 0) + 1;
            }
            const parts = Object.entries(counts).map(([action, count]) => {
              const isConnection =
                action === "connected" || action === "disconnected";
              const base = isConnection ? "connection" : "component";
              const noun = count === 1 ? base : `${base}s`;
              return `${action} ${count} ${noun}`;
            });
            setSuccessData({
              title: `Agent ${parts.join(", ")}`,
            });
          }
        })
        .catch((error) => {
          if (error?.name === "CanceledError") return;
          const isNetwork = error?.response || error?.request;
          console.error(
            "[FlowPage] Failed to reload flow after agent changes:",
            error,
          );
          setErrorData({
            title: isNetwork
              ? "Network error reloading flow after agent changes. Try refreshing."
              : "Error applying agent changes to canvas. Try refreshing.",
          });
        });

      return () => controller.abort();
    }
  }, [
    lastSettledAt,
    currentFlowId,
    applyFlowToCanvas,
    setSuccessData,
    setErrorData,
    clearEvents,
  ]);

  useEffect(() => {
    if (currentFlowId !== "") {
      isEmptyFlow.current = nodes.length === 0;
    }
  }, [currentFlowId]);

  const addComponent = useAddComponent();

  const handleGroupNode = useCallback(() => {
    if (effectiveLocked) return;
    takeSnapshot();
    const edgesState = useFlowStore.getState().edges;
    if (validateSelection(lastSelection!, edgesState).length === 0) {
      const clonedNodes = cloneDeep(useFlowStore.getState().nodes);
      const clonedEdges = cloneDeep(edgesState);
      const clonedSelection = cloneDeep(lastSelection);
      updateIds({ nodes: clonedNodes, edges: clonedEdges }, clonedSelection!);
      const { newFlow } = generateFlow(
        clonedSelection!,
        clonedNodes,
        clonedEdges,
        getRandomName(),
      );

      const newGroupNode = generateNodeFromFlow(newFlow, getNodeId);

      setNodes([
        ...clonedNodes.filter(
          (oldNodes) =>
            !clonedSelection?.nodes.some(
              (selectionNode) => selectionNode.id === oldNodes.id,
            ),
        ),
        newGroupNode,
      ]);
    } else {
      setErrorData({
        title: t("errors.invalidSelection"),
        list: validateSelection(lastSelection!, edgesState),
      });
    }
  }, [effectiveLocked, lastSelection, setNodes, setErrorData, takeSnapshot, t]);

  useEffect(() => {
    const handleMouseMove = (event) => {
      position.current = { x: event.clientX, y: event.clientY };
    };

    document.addEventListener("mousemove", handleMouseMove);

    return () => {
      document.removeEventListener("mousemove", handleMouseMove);
    };
  }, [lastCopiedSelection, lastSelection, takeSnapshot, selectionMenuVisible]);

  const { isFetching } = useGetBuildsQuery({ flowId: currentFlowId });

  const showCanvas =
    Object.keys(templates).length > 0 &&
    Object.keys(types).length > 0 &&
    !isFetching;

  useEffect(() => {
    setIsLoading(!showCanvas);
  }, [showCanvas]);

  useEffect(() => {
    useFlowStore.setState({ autoSaveFlow });
    return () => {
      // An unmounted editor no longer owns the flow being shown. Leave an
      // autosave the version sidebar or a newer editor registered.
      if (useFlowStore.getState().autoSaveFlow === autoSaveFlow) {
        useFlowStore.setState({ autoSaveFlow: undefined });
      }
    };
  }, [autoSaveFlow]);

  function handleUndo(e: KeyboardEvent) {
    if (isPreviewActive || effectiveLocked) return;
    if (!isWrappedWithClass(e, "noflow")) {
      e.preventDefault();
      (e as unknown as Event).stopImmediatePropagation();
      undo();
    }
  }

  function handleRedo(e: KeyboardEvent) {
    if (isPreviewActive || effectiveLocked) return;
    if (!isWrappedWithClass(e, "noflow")) {
      e.preventDefault();
      (e as unknown as Event).stopImmediatePropagation();
      redo();
    }
  }

  function handleGroup(e: KeyboardEvent) {
    if (isPreviewActive || effectiveLocked) return;
    if (selectionMenuVisible) {
      e.preventDefault();
      (e as unknown as Event).stopImmediatePropagation();
      handleGroupNode();
    }
  }

  function handleDuplicate(e: KeyboardEvent) {
    if (isPreviewActive || effectiveLocked) return;
    e.preventDefault();
    e.stopPropagation();
    (e as unknown as Event).stopImmediatePropagation();
    const selectedNode = nodes.filter((obj) => obj.selected);
    if (selectedNode.length > 0) {
      // Snapshot before pasting so the duplication is its own history entry.
      // Without this, undo falls back to the previous snapshot (e.g. a drag's
      // pre-move state) and reverts both the duplication and the prior action.
      takeSnapshot();
      paste(
        { nodes: selectedNode, edges: [] },
        {
          x: position.current.x,
          y: position.current.y,
        },
      );
    }
  }

  function handleCopy(e: KeyboardEvent) {
    const multipleSelection = lastSelection?.nodes
      ? lastSelection?.nodes.length > 0
      : false;
    const hasTextSelection =
      (window.getSelection()?.toString().length ?? 0) > 0;

    if (
      !isWrappedWithClass(e, "noflow") &&
      !hasTextSelection &&
      (isWrappedWithClass(e, "react-flow__node") || multipleSelection)
    ) {
      e.preventDefault();
      (e as unknown as Event).stopImmediatePropagation();
      if (lastSelection) {
        setLastCopiedSelection(_.cloneDeep(lastSelection));
      }
    }
  }

  function handleCut(e: KeyboardEvent) {
    if (isPreviewActive || effectiveLocked) return;
    if (!isWrappedWithClass(e, "noflow")) {
      e.preventDefault();
      (e as unknown as Event).stopImmediatePropagation();
      if (window.getSelection()?.toString().length === 0 && lastSelection) {
        setLastCopiedSelection(_.cloneDeep(lastSelection), true);
      }
    }
  }

  function handlePaste(e: KeyboardEvent) {
    if (isPreviewActive || effectiveLocked) return;
    if (!isWrappedWithClass(e, "noflow")) {
      e.preventDefault();
      (e as unknown as Event).stopImmediatePropagation();
      if (
        window.getSelection()?.toString().length === 0 &&
        lastCopiedSelection
      ) {
        takeSnapshot();
        paste(lastCopiedSelection, {
          x: position.current.x,
          y: position.current.y,
        });
      }
    }
  }

  function handleDelete(e: KeyboardEvent) {
    if (isPreviewActive) return;
    if (effectiveLocked) return;
    if (!isWrappedWithClass(e, "nodelete") && lastSelection) {
      e.preventDefault();
      (e as unknown as Event).stopImmediatePropagation();
      takeSnapshot();
      if (lastSelection.edges?.length) {
        track("Component Connection Deleted");
      }
      if (lastSelection.nodes?.length) {
        lastSelection.nodes.forEach((n) => {
          track("Component Deleted", { componentType: n.data.type });
        });
      }
      deleteNode(lastSelection.nodes.map((node) => node.id));
      deleteEdge(lastSelection.edges.map((edge) => edge.id));
    }
  }

  function handleEscape(e: KeyboardEvent) {
    if (e.key === "Escape") {
      setRightClickedNodeId(null);
    }
  }

  function handleDownload(e: KeyboardEvent) {
    if (!isWrappedWithClass(e, "noflow")) {
      e.preventDefault();
      (e as unknown as Event).stopImmediatePropagation();
      setOpenExportModal(true);
    }
  }

  const undoAction = useShortcutsStore((state) => state.undo);
  const redoAction = useShortcutsStore((state) => state.redo);
  const redoAltAction = useShortcutsStore((state) => state.redoAlt);
  const copyAction = useShortcutsStore((state) => state.copy);
  const duplicate = useShortcutsStore((state) => state.duplicate);
  const deleteAction = useShortcutsStore((state) => state.delete);
  const groupAction = useShortcutsStore((state) => state.group);
  const cutAction = useShortcutsStore((state) => state.cut);
  const pasteAction = useShortcutsStore((state) => state.paste);
  const downloadAction = useShortcutsStore((state) => state.download);
  //@ts-ignore
  useHotkeys(undoAction, handleUndo);
  //@ts-ignore
  useHotkeys(redoAction, handleRedo);
  //@ts-ignore
  useHotkeys(redoAltAction, handleRedo);
  //@ts-ignore
  useHotkeys(groupAction, handleGroup);
  //@ts-ignore
  useHotkeys(duplicate, handleDuplicate);
  //@ts-ignore
  useHotkeys(copyAction, handleCopy);
  //@ts-ignore
  useHotkeys(cutAction, handleCut);
  //@ts-ignore
  useHotkeys(pasteAction, handlePaste);
  //@ts-ignore
  useHotkeys(deleteAction, handleDelete);
  //@ts-ignore
  useHotkeys(downloadAction, handleDownload);
  //@ts-ignore
  useHotkeys("delete", handleDelete);
  //@ts-ignore
  useHotkeys("escape", handleEscape);

  const onConnectMod = useCallback(
    (params: Connection) => {
      if (effectiveLocked) return;
      // A connection that needs a field only opens the picker here. The
      // picker takes the undo snapshot when it adds the edge.
      if (connectionNeedsFieldMapping(params)) {
        onConnect(params);
        return;
      }
      takeSnapshot();
      onConnect(params);
      track("New Component Connection Added");
    },
    [effectiveLocked, takeSnapshot, onConnect],
  );

  const [helperLines, setHelperLines] = useState<HelperLinesState>({});
  const [isDragging, setIsDragging] = useState(false);
  const helperLineEnabled = useFlowStore((state) => state.helperLineEnabled);

  const onNodeDrag: OnNodeDrag = useCallback(
    (_, node) => {
      if (helperLineEnabled) {
        const currentHelperLines = getHelperLines(node, nodes);
        setHelperLines(currentHelperLines);
      }
    },
    [helperLineEnabled, nodes],
  );

  const onNodeDragStart: OnNodeDrag = useCallback(
    (_, node) => {
      // 👇 make dragging a node undoable
      takeSnapshot();
      setIsDragging(true);
      isPointerDragRef.current = true;
      // 👉 you can place your event handlers here
    },
    [takeSnapshot],
  );

  const onNodeDragStop: OnNodeDrag = useCallback(
    (_, node) => {
      // 👇 make moving the canvas undoable
      autoSaveFlow();
      updateCurrentFlow({ nodes });
      setPositionDictionary({});
      setIsDragging(false);
      isPointerDragRef.current = false;
      setHelperLines({});
    },
    [
      takeSnapshot,
      autoSaveFlow,
      nodes,
      edges,
      reactFlowInstance,
      setPositionDictionary,
    ],
  );

  const onNodesChangeWithHelperLines = useCallback(
    (changes: NodeChange<AllNodeType>[]) => {
      if (!helperLineEnabled) {
        onNodesChange(changes);
        return;
      }

      // Apply snapping to position changes during drag
      const modifiedChanges = changes.map((change) => {
        if (
          change.type === "position" &&
          "dragging" in change &&
          "position" in change &&
          "id" in change &&
          isDragging
        ) {
          const nodeId = change.id as string;
          const draggedNode = nodes.find((n) => n.id === nodeId);

          if (draggedNode && change.position) {
            const updatedNode = {
              ...draggedNode,
              position: change.position,
            };

            const snapPosition = getSnapPosition(updatedNode, nodes);

            // Only snap if we're actively dragging
            if (change.dragging) {
              // Apply snap if there's a significant difference
              if (
                Math.abs(snapPosition.x - change.position.x) > 0.1 ||
                Math.abs(snapPosition.y - change.position.y) > 0.1
              ) {
                return {
                  ...change,
                  position: snapPosition,
                };
              }
            } else {
              // This is the final position change when drag ends
              // Force snap to ensure it stays where it should
              return {
                ...change,
                position: snapPosition,
              };
            }
          }
        }
        return change;
      });

      onNodesChange(modifiedChanges);
    },
    [onNodesChange, nodes, isDragging, helperLineEnabled],
  );

  // Arrow-key node moves (keyboard a11y) don't pass through the drag
  // handlers, so this wrapper gives them the same undo snapshot + autosave
  // treatment a pointer drag gets.
  const persistKeyboardMove = useCallback(() => {
    autoSaveFlow();
    updateCurrentFlow({ nodes: useFlowStore.getState().nodes });
  }, [autoSaveFlow, updateCurrentFlow]);

  // On unmount the debounced autosave would fire after navigation, when the
  // store can already hold a different flow — flush it while it still holds
  // this one.
  const flushKeyboardMove = useCallback(() => {
    persistKeyboardMove();
    void autoSaveFlow.flush?.();
  }, [persistKeyboardMove, autoSaveFlow]);

  const onNodesChangeWithKeyboardPersistence = useKeyboardMovePersistence(
    onNodesChangeWithHelperLines,
    isPointerDragRef,
    takeSnapshot,
    persistKeyboardMove,
    undefined,
    flushKeyboardMove,
  );

  const onSelectionDragStart: SelectionDragHandler = useCallback(() => {
    takeSnapshot();
    // A selection-rect drag never fires the node drag handlers, so it must
    // mark the pointer-drag ref itself or the keyboard-move wrapper would
    // read its position changes as arrow-key moves (double snapshot).
    isPointerDragRef.current = true;
  }, [takeSnapshot]);

  const onSelectionDragStop: SelectionDragHandler = useCallback(() => {
    isPointerDragRef.current = false;
  }, []);

  const onDragOver = useCallback((event: React.DragEvent) => {
    event.preventDefault();
    if (event.dataTransfer.types.some((types) => isSupportedNodeTypes(types))) {
      event.dataTransfer.dropEffect = "move";
    } else {
      event.dataTransfer.dropEffect = "copy";
    }
  }, []);

  const onDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();
      if (effectiveLocked) return;
      const grabbingElement =
        document.getElementsByClassName("cursor-grabbing");
      if (grabbingElement.length > 0) {
        document.body.removeChild(grabbingElement[0]);
      }
      if (event.dataTransfer.types.some((type) => isSupportedNodeTypes(type))) {
        takeSnapshot();

        const datakey = event.dataTransfer.types.find((type) =>
          isSupportedNodeTypes(type),
        );

        // Extract the data from the drag event and parse it as a JSON object
        const data: { type: string; node?: APIClassType } = JSON.parse(
          event.dataTransfer.getData(datakey!),
        );

        addComponent(data.node!, data.type, {
          x: event.clientX,
          y: event.clientY,
        });
      } else if (event.dataTransfer.types.some((types) => types === "Files")) {
        takeSnapshot();
        const position = {
          x: event.clientX,
          y: event.clientY,
        };
        uploadFlow({
          files: Array.from(event.dataTransfer.files!),
          position: position,
        }).catch((error) => {
          setErrorData({
            title: t("errors.upload"),
            list: [(error as Error).message],
          });
        });
      } else {
        setErrorData({
          title: t("errors.wrongFileType"),
          list: [t("errors.uploadJsonOnly")],
        });
      }
    },
    [effectiveLocked, takeSnapshot, addComponent],
  );

  const onEdgeUpdateStart = useCallback(() => {
    edgeUpdateSuccessful.current = false;
  }, []);

  const onEdgeUpdate = useCallback(
    (oldEdge: EdgeType, newConnection: Connection) => {
      if (isValidConnection(newConnection, nodes, edges)) {
        const mapping = fieldMappingAfterReconnect(
          oldEdge,
          newConnection,
          useFlowStore.getState().nodes,
        );
        if (mapping.needsPicker) {
          // The new input can take only one field. The old edge is removed
          // when the drag ends, and the picker adds the new one.
          openFieldMapping({ mode: "create", connection: newConnection });
          return;
        }
        edgeUpdateSuccessful.current = true;
        oldEdge.data = {
          targetHandle: scapeJSONParse(newConnection.targetHandle!),
          sourceHandle: scapeJSONParse(newConnection.sourceHandle!),
          ...(mapping.fieldMapping && { fieldMapping: mapping.fieldMapping }),
        };
        setEdges((els) => reconnectEdge(oldEdge, newConnection, els));
      }
    },
    [setEdges, openFieldMapping],
  );

  const onEdgeUpdateEnd = useCallback((_, edge: Edge): void => {
    if (!edgeUpdateSuccessful.current) {
      setEdges((eds) => eds.filter((edg) => edg.id !== edge.id));
    }
    edgeUpdateSuccessful.current = true;
  }, []);

  const [selectionEnded, setSelectionEnded] = useState(true);

  const onSelectionEnd = useCallback(() => {
    setSelectionEnded(true);
  }, []);
  const onSelectionStart = useCallback((event: MouseEvent) => {
    event.preventDefault();
    setSelectionEnded(false);
  }, []);

  useCanvasDragSelectFix(reactFlowWrapper);
  usePresentationalEdgeSvgs(reactFlowWrapper);

  // Workaround to show the menu only after the selection has ended.
  useEffect(() => {
    if (selectionEnded && lastSelection && lastSelection.nodes.length > 1) {
      setSelectionMenuVisible(true);
    } else {
      setSelectionMenuVisible(false);
    }
  }, [selectionEnded, lastSelection]);

  const onSelectionChange = useCallback(
    (flow: OnSelectionChangeParams): void => {
      setLastSelection(flow);
      if (flow.nodes && (flow.nodes.length === 0 || flow.nodes.length > 1)) {
        setRightClickedNodeId(null);
      }
    },
    [setRightClickedNodeId],
  );

  const onNodeContextMenu = useCallback(
    (event: React.MouseEvent, node: AllNodeType) => {
      // Overlays opened from a node (model providers modal, parameter popovers)
      // render through portals, so React bubbles their events to this handler
      // even though their DOM sits outside the node. Leave those alone: the
      // browser menu must open and the node behind must not react.
      if (isEventFromOutsideElement(event)) return;
      event.preventDefault();
      if (effectiveLocked) return;

      // Set the right-clicked node ID to show its dropdown menu
      setRightClickedNodeId(node.id);

      // Focus/select the right-clicked node (same as left-click behavior)
      setNodes((currentNodes) => {
        return currentNodes.map((n) => ({
          ...n,
          selected: n.id === node.id,
        }));
      });
    },
    [effectiveLocked, setRightClickedNodeId, setNodes],
  );

  const onPaneClick = useCallback(() => {
    setFilterEdge([]);
    setFilterComponent("");
    setRightClickedNodeId(null);
  }, [setFilterEdge, setFilterComponent, setRightClickedNodeId]);

  const handleEdgeClick = (event, edge) => {
    if (effectiveLocked) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    const color =
      nodeColorsName[edge?.data?.sourceHandle?.output_types[0]] || "cyan";

    const accentColor = `hsl(var(--datatype-${color}))`;
    reactFlowWrapper.current?.style.setProperty("--selected", accentColor);
  };

  const handleKeyDown = (e: KeyboardEvent) => {
    if (effectiveLocked) {
      e.preventDefault();
      e.stopPropagation();
    }
  };

  // Listen for a global event to start the add-note flow from outside components.
  // Immediately places the note above the toolbar so the user can drag it right away.
  useEffect(() => {
    const handleStartAddNote = () => {
      if (effectiveLocked) {
        window.dispatchEvent(new Event("lf:end-add-note"));
        return;
      }
      const toolbar = document.querySelector(
        "[data-testid='main_canvas_controls']",
      );
      const screenPos = computeNoteScreenPosition(
        toolbar?.getBoundingClientRect(),
      );
      const notePosition = reactFlowInstance?.screenToFlowPosition(screenPos);

      const data = {
        node: {
          description: "",
          display_name: "",
          documentation: "",
          template: {},
        },
        type: "note",
      };
      const newId = getNodeId(data.type);

      const newNode: NoteNodeType = {
        id: newId,
        type: "noteNode",
        position: notePosition ?? { x: 0, y: 0 },
        width: NOTE_NODE_MIN_WIDTH,
        height: NOTE_NODE_MIN_HEIGHT,
        selected: false,
        data: { ...data, id: newId },
      };

      setNodes((nds) => nds.concat(newNode));
      window.dispatchEvent(new Event("lf:end-add-note"));
    };

    window.addEventListener("lf:start-add-note", handleStartAddNote);
    return () => {
      window.removeEventListener("lf:start-add-note", handleStartAddNote);
    };
  }, [effectiveLocked, reactFlowInstance, getNodeId, setNodes]);

  // ReactFlow's `fitView` prop only fits whatever was measured in the first
  // internals batch; this re-fits once the whole graph has dimensions.
  useFitViewWhenMeasured(FIT_VIEW_OPTIONS);

  // Get inspection panel visibility from store
  const inspectionPanelVisible = useFlowStore(
    (state) => state.inspectionPanelVisible,
  );

  // Determine if a single generic node is selected
  const hasSingleGenericNodeSelected =
    lastSelection?.nodes?.length === 1 &&
    lastSelection.nodes[0].type === "genericNode";

  // Get the fresh node data from the store instead of using stale reference
  const selectedNodeId = hasSingleGenericNodeSelected
    ? lastSelection.nodes[0].id
    : null;
  const selectedNode = selectedNodeId
    ? (nodes.find((n) => n.id === selectedNodeId) as AllNodeType)
    : null;

  // Determine if InspectionPanel should be visible
  const showInspectionPanel = inspectionPanelVisible && !!selectedNode;

  // Handler to close the inspection panel by deselecting all nodes
  const handleCloseInspectionPanel = useCallback(() => {
    setNodes((nds) =>
      nds.map((node) => ({
        ...node,
        selected: false,
      })),
    );
  }, [setNodes]);

  useEffect(() => {
    if (inspectionPanelVisible) {
      setSelectionMenuVisible(false);
    }
  }, [inspectionPanelVisible]);

  return (
    <div className="h-full w-full bg-canvas" ref={reactFlowWrapper}>
      {showCanvas ? (
        <>
          <div id="react-flow-id" className="h-full w-full bg-canvas relative">
            {!isWelcomeOpen && <MemoizedSidebarTrigger />}
            {!view && !isWelcomeOpen && (
              <>
                <MemoizedCanvasControls
                  selectedNode={selectedNode}
                  isAgentWorking={isAgentWorking}
                  isReadOnly={isPermissionReadOnly}
                />
                {!isPreviewActive && <FlowToolbar />}
                {inspectionPanelVisible && !effectiveLocked && (
                  <InspectionPanel selectedNode={selectedNode} />
                )}
              </>
            )}
            <SelectionMenu
              lastSelection={lastSelection}
              isVisible={selectionMenuVisible && !effectiveLocked}
              nodes={lastSelection?.nodes}
              onClick={handleGroupNode}
            />
            <ReactFlow<AllNodeType, EdgeType>
              aria-label={t("flow.canvasLabel")}
              nodes={nodesWithAriaLabel}
              edges={edgesWithAriaLabel}
              onNodesChange={onNodesChangeWithKeyboardPersistence}
              onEdgesChange={onEdgesChange}
              onConnect={
                effectiveLocked || isPreviewActive ? undefined : onConnectMod
              }
              disableKeyboardA11y={false}
              ariaLabelConfig={ariaLabelConfig}
              nodesFocusable={!effectiveLocked && !isPreviewActive}
              edgesFocusable={!effectiveLocked && !isPreviewActive}
              nodesDraggable={!isPreviewActive && !effectiveLocked}
              nodesConnectable={!isPreviewActive && !effectiveLocked}
              elementsSelectable={!isPreviewActive && !effectiveLocked}
              onInit={setReactFlowInstance}
              nodeTypes={nodeTypes}
              onReconnect={
                effectiveLocked || isPreviewActive ? undefined : onEdgeUpdate
              }
              onReconnectStart={
                effectiveLocked || isPreviewActive
                  ? undefined
                  : onEdgeUpdateStart
              }
              onReconnectEnd={
                effectiveLocked || isPreviewActive ? undefined : onEdgeUpdateEnd
              }
              onNodeDrag={
                isPreviewActive || effectiveLocked ? undefined : onNodeDrag
              }
              onNodeDragStart={
                isPreviewActive || effectiveLocked ? undefined : onNodeDragStart
              }
              onSelectionDragStart={
                isPreviewActive || effectiveLocked
                  ? undefined
                  : onSelectionDragStart
              }
              onSelectionDragStop={
                isPreviewActive || effectiveLocked
                  ? undefined
                  : onSelectionDragStop
              }
              elevateEdgesOnSelect={false}
              onSelectionEnd={
                isPreviewActive || effectiveLocked ? undefined : onSelectionEnd
              }
              onSelectionStart={
                isPreviewActive || effectiveLocked
                  ? undefined
                  : onSelectionStart
              }
              connectionRadius={30}
              edgeTypes={edgeTypes}
              connectionLineComponent={ConnectionLineComponent}
              onDragOver={
                isPreviewActive || effectiveLocked ? undefined : onDragOver
              }
              onNodeDragStop={
                isPreviewActive || effectiveLocked ? undefined : onNodeDragStop
              }
              onDrop={isPreviewActive || effectiveLocked ? undefined : onDrop}
              onSelectionChange={onSelectionChange}
              deleteKeyCode={[]}
              fitView={isEmptyFlow.current ? false : true}
              fitViewOptions={FIT_VIEW_OPTIONS}
              className="theme-attribution"
              tabIndex={effectiveLocked ? -1 : undefined}
              minZoom={MIN_ZOOM}
              maxZoom={MAX_ZOOM}
              zoomOnScroll={!view}
              zoomOnPinch={!view}
              selectNodesOnDrag={false}
              panOnDrag={!view}
              panActivationKeyCode={""}
              proOptions={{ hideAttribution: true }}
              onPaneClick={onPaneClick}
              onEdgeClick={handleEdgeClick}
              onKeyDown={handleKeyDown}
              onNodeContextMenu={onNodeContextMenu}
            >
              {!effectiveLocked && <UpdateAllComponents />}
              {/* The dot grid is pure decoration. ReactFlow's <Background>
                  does not forward DOM props, so the only way to reach its
                  <svg> is a wrapper; `display: contents` keeps it out of the
                  layout entirely. */}
              <div aria-hidden="true" style={{ display: "contents" }}>
                <MemoizedBackground />
              </div>
              {helperLineEnabled && <HelperLines helperLines={helperLines} />}
            </ReactFlow>
            <FlowBuildingComponent />
            <FieldMappingDialog />
            {bannerVisible && (
              <div
                className={`pointer-events-none absolute inset-0 z-50 ${bannerExiting ? "agent-badge-exit" : "agent-badge-enter"}`}
              >
                <CanvasBadge>
                  <ForwardedIconComponent
                    name="Loader2"
                    className="h-4 w-4 animate-spin"
                  />
                  <span
                    key={bannerExiting ? "exit" : bannerText}
                    className={
                      bannerExiting ? "text-sm" : "agent-text-enter text-sm"
                    }
                  >
                    {bannerText}
                  </span>
                </CanvasBadge>
              </div>
            )}
            {isPreviewActive && <VersionPreviewOverlay />}
            {/* Welcome overlay surfaces on freshly-created empty flows —
                its visibility is driven entirely by the
                ``flowBuilderWelcomeStore`` which is primed by the
                "New Flow" button on the home page. */}
            {!effectiveLocked && <FlowBuilderWelcomeMount />}
            {currentFlowId && (
              <>
                <ConflictCanvasFrame flowId={currentFlowId} />
                <ConflictBanner flowId={currentFlowId} />
                <RestoreDraftBanner flowId={currentFlowId} />
              </>
            )}
          </div>
        </>
      ) : (
        <div className="flex h-full w-full items-center justify-center">
          <CustomLoader remSize={20} />
        </div>
      )}
      <ExportModal open={openExportModal} setOpen={setOpenExportModal} />
      <DuplicateFlowModal />
    </div>
  );
}
