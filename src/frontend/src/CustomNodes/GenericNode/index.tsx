import { useUpdateNodeInternals } from "@xyflow/react";
import { cloneDeep } from "lodash";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { useTranslation } from "react-i18next";
import { useShallow } from "zustand/react/shallow";
import {
  blockedStopsExecution,
  isBlockedByCatalogPolicy,
  updateDropsSavedFields,
} from "@/CustomNodes/helpers/check-code-validity";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import TriggerNodeControls from "@/components/core/triggers/TriggerNodeControls";
import { useIsFlowReadOnly } from "@/contexts/permissionsContext";
import { usePostValidateComponentCode } from "@/controllers/API/queries/nodes/use-post-validate-component-code";
import { CustomNodeStatus } from "@/customization/components/custom-NodeStatus";
import { ENABLE_TRIGGERS } from "@/customization/feature-flags";
import { useNodeChange } from "@/hooks/use-history-changes";
import UpdateComponentModal from "@/modals/updateComponentModal";
import LiveEditLabel from "@/multiplayer/components/LiveEditLabel";
import { useLiveHighlight } from "@/multiplayer/use-live-highlight";
import { useAlternate } from "@/shared/hooks/use-alternate";
import { useAgentActivityStore } from "@/stores/agentActivityStore";
import type { FlowStoreType } from "@/types/zustand/flow";
import { isTriggerComponent } from "@/utils/trigger-component";
import { Button } from "../../components/ui/button";
import { ICON_STROKE_WIDTH } from "../../constants/constants";
import NodeToolbarComponent from "../../pages/FlowPage/components/nodeToolbarComponent";
import { useChangeOnUnfocus } from "../../shared/hooks/use-change-on-unfocus";
import useAlertStore from "../../stores/alertStore";
import useFlowStore, {
  completeNodeUpdate,
  registerNodeUpdate,
} from "../../stores/flowStore";
import useFlowsManagerStore from "../../stores/flowsManagerStore";
import { useShortcutsStore } from "../../stores/shortcuts";
import { useTypesStore } from "../../stores/typesStore";
import { useUtilityStore } from "../../stores/utilityStore";
import type { OutputFieldType, VertexBuildTypeAPI } from "../../types/api";
import type { NodeDataType } from "../../types/flow";
import { authorColor } from "../../utils/author-color";
import { scapedJSONStringfy } from "../../utils/reactflowUtils";
import { classNames, cn } from "../../utils/utils";
import { processNodeAdvancedFields } from "../helpers/process-node-advanced-fields";
import useUpdateNodeCode from "../hooks/use-update-node-code";
import NodeDescription from "./components/NodeDescription";
import NodeHistoryChange from "./components/NodeHistoryChange";
import NodeLegacyComponent from "./components/NodeLegacyComponent";
import NodeName from "./components/NodeName";
import NodeOutputs from "./components/NodeOutputParameter/NodeOutputs";
import NodeUpdateComponent from "./components/NodeUpdateComponent";
import { NodeIcon } from "./components/nodeIcon";
import RenderInputParameters from "./components/RenderInputParameters";
import { useBuildStatus } from "./hooks/use-get-build-status";

const MemoizedRenderInputParameters = memo(RenderInputParameters);
const MemoizedNodeIcon = memo(NodeIcon);
const MemoizedNodeName = memo(NodeName);
const MemoizedNodeStatus = memo(CustomNodeStatus);
const MemoizedNodeDescription = memo(NodeDescription);
const MemoizedNodeOutputs = memo(NodeOutputs);

const _HiddenOutputsButton = memo(
  ({
    showHiddenOutputs,
    onClick,
  }: {
    showHiddenOutputs: boolean;
    onClick: () => void;
  }) => {
    const { t } = useTranslation();
    return (
      <Button
        unstyled
        className="group flex h-[1.25rem] w-[1.25rem] items-center justify-center rounded-full border bg-muted hover:text-foreground"
        onClick={onClick}
        aria-label={
          showHiddenOutputs
            ? t("flow.tooltipHiddenOutputsCollapse")
            : t("flow.tooltipHiddenOutputsExpand")
        }
      >
        <ForwardedIconComponent
          name={showHiddenOutputs ? "ChevronsDownUp" : "ChevronsUpDown"}
          className="h-3 w-3 text-placeholder-foreground group-hover:text-foreground"
        />
      </Button>
    );
  },
);

function GenericNode({
  data,
  selected,
}: {
  data: NodeDataType;
  selected?: boolean;
  xPos?: number;
  yPos?: number;
}): JSX.Element {
  const { t } = useTranslation();
  const [borderColor, setBorderColor] = useState<string>("");
  const [loadingUpdate, setLoadingUpdate] = useState(false);
  const [showHiddenOutputs, setShowHiddenOutputs] = useState(false);
  const [_validationStatus, setValidationStatus] =
    useState<VertexBuildTypeAPI | null>(null);
  const [openUpdateModal, setOpenUpdateModal] = useState(false);

  const types = useTypesStore((state) => state.types);
  const templates = useTypesStore((state) => state.templates);
  const deleteNode = useFlowStore((state) => state.deleteNode);
  const setNode = useFlowStore((state) => state.setNode);
  const updateNodeInternals = useUpdateNodeInternals();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const takeSnapshot = useFlowsManagerStore((state) => state.takeSnapshot);
  const edges = useFlowStore((state) => state.edges);
  const isAgentTouched = useAgentActivityStore((state) =>
    Boolean(state.touchedNodeIds[data.id]),
  );
  const setEdges = useFlowStore((state) => state.setEdges);
  const shortcuts = useShortcutsStore((state) => state.shortcuts);
  const buildStatus = useBuildStatus(data, data.id);
  const dismissedNodes = useFlowStore((state) => state.dismissedNodes);
  const addDismissedNodes = useFlowStore((state) => state.addDismissedNodes);
  const removeDismissedNodes = useFlowStore(
    (state) => state.removeDismissedNodes,
  );
  const currentFlowId = useFlowStore((state) => state.currentFlow?.id);
  const isReadOnly = useIsFlowReadOnly(currentFlowId);
  // A locked flow can still be selected to inspect its run data, but not changed.
  const isFlowLocked = useFlowStore(
    (state) => state.currentFlow?.locked ?? false,
  );
  // Set only while a point in the flow's history is previewed.
  const historyChange = useNodeChange(data.id);
  const liveAuthor = useLiveHighlight("node", data.id);
  const outlineAuthor = historyChange?.actor ?? liveAuthor;

  const blockedComponentTypes = useUtilityStore(
    (state) => state.blockedComponentTypes,
  );
  const allowCustomComponents = useUtilityStore(
    (state) => state.allowCustomComponents,
  );

  const dismissedNodesLegacy = useFlowStore(
    (state) => state.dismissedNodesLegacy,
  );
  const addDismissedNodesLegacy = useFlowStore(
    (state) => state.addDismissedNodesLegacy,
  );

  const dismissAll = useMemo(
    () => dismissedNodes.includes(data.id),
    [dismissedNodes, data.id],
  );
  const dismissAllLegacy = useMemo(
    () => dismissedNodesLegacy.includes(data.id),
    [dismissedNodesLegacy, data.id],
  );

  const showNode = data.showNode ?? true;

  const getValidationStatus = useCallback((data) => {
    setValidationStatus(data);
    return null;
  }, []);

  const { mutateAsync: validateComponentCode } = usePostValidateComponentCode();

  const [editNameDescription, toggleEditNameDescription, set] =
    useAlternate(false);

  useEffect(() => {
    if (isReadOnly) {
      set(false);
      setOpenUpdateModal(false);
    }
  }, [isReadOnly, set]);

  const componentUpdate = useFlowStore(
    useShallow((state: FlowStoreType) =>
      state.componentsToUpdate.find((component) => component.id === data.id),
    ),
  );

  const {
    outdated: isOutdated,
    blocked: isBlocked,
    breakingChange: hasBreakingChange,
    userEdited: isUserEdited,
    retired: isRetired,
    retiredIn,
  } = componentUpdate ?? {
    outdated: false,
    blocked: false,
    breakingChange: false,
    userEdited: false,
    retired: false,
    retiredIn: undefined,
  };

  const updateNodeCode = useUpdateNodeCode(
    data?.id,
    data.node!,
    setNode,
    updateNodeInternals,
  );

  useEffect(() => {
    updateNodeInternals(data.id);
  }, [data.node.template]);

  useEffect(() => {
    if (data.node?.template) return;

    setErrorData({
      title: t("node.errorNoTemplate", { name: data.node?.display_name }),
      list: [
        t("node.errorNoTemplateDetail", { name: data.node?.display_name }),
        t("node.errorNoTemplateContact"),
      ],
    });
    if (!isReadOnly) {
      takeSnapshot();
      deleteNode(data.id);
    }
  }, [
    data.id,
    data.node?.display_name,
    data.node?.template,
    deleteNode,
    isReadOnly,
    setErrorData,
    t,
    takeSnapshot,
  ]);

  const handleUpdateCode = useCallback(
    async (confirmed: boolean = false): Promise<void> => {
      if (isReadOnly) return;
      if (!confirmed && (hasBreakingChange || isUserEdited)) {
        setOpenUpdateModal(true);
        return;
      }

      const thisNodeTemplate = templates[data.type]?.template;
      if (!thisNodeTemplate?.code || !data.node) {
        setErrorData({
          title: t("node.errorUpdatingCode"),
          list: [
            t("node.errorUpdatingCodeDetail"),
            t("node.errorUpdatingCodeReport"),
          ],
        });
        throw new Error(`Unable to update component ${data.id}`);
      }

      const currentCode = thisNodeTemplate.code.value;
      setLoadingUpdate(true);
      registerNodeUpdate(data.id);

      try {
        const validation = await validateComponentCode({
          code: currentCode,
          frontend_node: data.node,
        });
        if (!validation) return;
        const { data: resData, type } = validation;
        if (!resData || !type) {
          throw new Error(`Validation returned no update for ${data.id}`);
        }

        const newNode = processNodeAdvancedFields(resData, edges, data.id);
        if (!confirmed && updateDropsSavedFields(data.node, newNode)) {
          setOpenUpdateModal(true);
          return;
        }
        takeSnapshot();
        updateNodeCode(newNode, currentCode, "code", type);
        removeDismissedNodes([data.id]);
      } catch (error) {
        setErrorData({
          title: t("node.errorUpdatingCode"),
          list: [
            t("node.errorUpdatingCodeDetail"),
            t("node.errorUpdatingCodeReport"),
          ],
        });
        console.error(error);
        throw error;
      } finally {
        setLoadingUpdate(false);
        completeNodeUpdate(data.id);
      }
    },
    [
      data,
      templates,
      hasBreakingChange,
      isUserEdited,
      edges,
      updateNodeCode,
      validateComponentCode,
      setErrorData,
      takeSnapshot,
      isReadOnly,
      removeDismissedNodes,
      t,
    ],
  );

  const handleUpdateCodeWShortcut = useCallback(() => {
    if (isOutdated && !isRetired && selected && !isFlowLocked) {
      void handleUpdateCode().catch(() => undefined);
    }
  }, [isOutdated, isRetired, selected, isFlowLocked, handleUpdateCode]);

  const update = useShortcutsStore((state) => state.update);
  useHotkeys(update, handleUpdateCodeWShortcut, { preventDefault: true });

  const isToolMode = useMemo(
    () =>
      data.node?.outputs?.some(
        (output) => output.name === "component_as_tool",
      ) ??
      data.node?.tool_mode ??
      false,
    [data.node?.outputs, data.node?.tool_mode],
  );

  const hasOutputs = useMemo(
    () => data.node?.outputs && data.node.outputs.length > 0,
    [data.node?.outputs],
  );

  const nodeRef = useRef<HTMLDivElement>(null);

  useChangeOnUnfocus({
    selected,
    value: editNameDescription,
    onChange: set,
    defaultValue: false,
    shouldChangeValue: (value) => value === true,
    nodeRef,
    callback: toggleEditNameDescription,
  });

  const { shownOutputs, hiddenOutputs } = useMemo(() => {
    const shownOutputs: typeof data.node.outputs = [];
    const hiddenOutputs: typeof data.node.outputs = [];
    (data.node?.outputs ?? []).forEach((output) => {
      if (output.hidden) {
        hiddenOutputs.push(output);
      } else {
        shownOutputs.push(output);
      }
    });
    return { shownOutputs, hiddenOutputs };
  }, [data.node?.outputs]);

  const [selectedOutput, setSelectedOutput] = useState<OutputFieldType | null>(
    () =>
      data.node?.outputs?.find(
        (output) => output.name === data?.selected_output,
      ) || null,
  );

  const handleSelectOutput = useCallback(
    (output: OutputFieldType | null) => {
      if (isReadOnly || !output) return;
      setSelectedOutput(output);

      setEdges((eds) => {
        return eds.map((edge) => {
          if (edge.source === data.id && edge.data?.sourceHandle) {
            const sourceHandle = edge.data.sourceHandle;
            if (sourceHandle.name === output.name) {
              const newSourceHandle = {
                ...sourceHandle,
                output_types: [output.selected ?? output.types[0]],
              };
              const newSourceHandleId = scapedJSONStringfy(newSourceHandle);

              return {
                ...edge,
                sourceHandle: newSourceHandleId,
                data: {
                  ...edge.data,
                  sourceHandle: newSourceHandle,
                },
              };
            }
          }
          return edge;
        });
      });

      setNode(data.id, (oldNode) => {
        const newNode = cloneDeep(oldNode);
        if (newNode.data.node?.outputs) {
          newNode.data.node.outputs.forEach((out) => {
            if (out.selected) {
              out.selected = undefined;
            }
          });

          const outputIndex = newNode.data.node.outputs.findIndex(
            (o) => o.name === output.name,
          );
          if (outputIndex !== -1) {
            const outputTypes = output.types || [];
            const defaultType =
              outputTypes.length > 0 ? outputTypes[0] : undefined;
            newNode.data.node.outputs[outputIndex].selected =
              output.selected ?? defaultType;
          }

          const selectedOutput = newNode.data.node.outputs[outputIndex]?.name;
          (newNode.data as NodeDataType).selected_output = selectedOutput;
        }

        return newNode;
      });
      updateNodeInternals(data.id);
    },
    [data.id, isReadOnly, setNode, setEdges, updateNodeInternals],
  );

  useEffect(() => {
    if (
      data?.selected_output ||
      (data?.node?.outputs?.filter((output) => !output.group_outputs)?.length ??
        0) <= 1
    )
      return;
    const defaultOutput =
      data.node?.outputs?.find((output) => output.selected) ??
      data.node?.outputs?.find((output) => !output.group_outputs) ??
      null;
    handleSelectOutput(defaultOutput);
  }, [data.node?.outputs, data?.selected_output, handleSelectOutput]);

  // Sync local `selectedOutput` state when `data.selected_output` is mutated
  // from outside the component (e.g. the agentic flow_builder updating the
  // dropdown after wiring a non-default output). Without this the local state
  // stays at the initial value captured by `useState(...)` and the dropdown
  // never reflects programmatic changes.
  useEffect(() => {
    const newSelected =
      data.node?.outputs?.find(
        (output) => output.name === data?.selected_output,
      ) || null;
    if (newSelected?.name !== selectedOutput?.name) {
      setSelectedOutput(newSelected);
    }
  }, [data?.selected_output, data.node?.outputs, selectedOutput?.name]);

  const [hasChangedNodeDescription, setHasChangedNodeDescription] =
    useState(false);

  const editedNameDescription =
    editNameDescription && hasChangedNodeDescription;

  const hasDescription = useMemo(() => {
    return data.node?.description && data.node?.description !== "";
  }, [data.node?.description]);

  const selectedNodesCount = useMemo(() => {
    return useFlowStore.getState().nodes.filter((node) => node.selected).length;
  }, [selected]);

  const rightClickedNodeId = useFlowStore((state) => state.rightClickedNodeId);

  // A node whose template has gone missing is always surfaced. Previously this
  // only happened while custom components were disabled, so a component an
  // administrator removed from the catalog left the node looking healthy until
  // the flow was run.
  // A user's own custom component has no template either, so the banner only
  // treats a missing one as a problem where it actually stops the node.
  const blockedByPolicy = isBlockedByCatalogPolicy(
    blockedComponentTypes,
    data.type,
  );
  const blockedIsFatal = blockedStopsExecution(
    allowCustomComponents,
    blockedComponentTypes,
    data.type,
  );

  const shouldShowUpdateComponent = useMemo(
    () =>
      (isBlocked && blockedIsFatal) ||
      (!isRetired &&
        (!allowCustomComponents
          ? isOutdated || hasBreakingChange
          : (isOutdated || hasBreakingChange) && !isUserEdited && !dismissAll)),
    [
      isBlocked,
      blockedIsFatal,
      isRetired,
      isOutdated,
      hasBreakingChange,
      isUserEdited,
      dismissAll,
      allowCustomComponents,
    ],
  );

  // A retired component's bar cannot be dismissed: the component fails when the flow runs.
  const shouldShowLegacyComponent = useMemo(
    () =>
      isRetired ||
      ((data.node?.legacy || data.node?.replacement) && !dismissAllLegacy),
    [isRetired, data.node?.legacy, data.node?.replacement, dismissAllLegacy],
  );

  const memoizedNodeToolbarComponent = useMemo(() => {
    const isRightClicked = rightClickedNodeId === data.id;
    const isSelectedSingle = selected && selectedNodesCount === 1;
    const shouldShowToolbar =
      !isReadOnly && !isFlowLocked && (isSelectedSingle || isRightClicked);

    return shouldShowToolbar ? (
      <>
        <div
          className={cn(
            "absolute -top-12 left-1/2 z-50 -translate-x-1/2",
            "transform transition-all duration-300 ease-out",
          )}
        >
          <NodeToolbarComponent
            data={data}
            deleteNode={(id) => {
              takeSnapshot();
              deleteNode(id);
            }}
            setShowNode={(show) => {
              setNode(data.id, (old) => ({
                ...old,
                data: { ...old.data, showNode: show },
              }));
            }}
            numberOfOutputHandles={shownOutputs.length ?? 0}
            showNode={showNode}
            updateNode={() => void handleUpdateCode().catch(() => undefined)}
            isOutdated={
              isOutdated && !isRetired && (dismissAll || isUserEdited)
            }
            isUserEdited={isUserEdited}
            hasBreakingChange={hasBreakingChange}
            openDropdownOnRightClick={isRightClicked}
          />
        </div>
        <div className="-z-10">
          <Button
            unstyled
            onClick={() => {
              toggleEditNameDescription();
              setHasChangedNodeDescription(false);
            }}
            className={cn(
              "nodrag absolute left-1/2 z-50 flex h-6 w-6 cursor-pointer items-center justify-center rounded-md",
              "transform transition-all duration-300 ease-out",
              showNode
                ? "top-2 translate-x-[10.4rem]"
                : "top-0 translate-x-[6.4rem]",
              editedNameDescription
                ? "bg-accent-emerald"
                : "bg-zinc-foreground",
            )}
            data-testid={
              editedNameDescription
                ? "node-save-name-description-button"
                : "node-edit-name-description-button"
            }
            aria-label={
              editedNameDescription
                ? t("node.saveNodeDetails")
                : t("node.editNodeDetails")
            }
          >
            <ForwardedIconComponent
              name={editedNameDescription ? "Check" : "PencilLine"}
              strokeWidth={ICON_STROKE_WIDTH}
              className={cn(
                editedNameDescription
                  ? "text-accent-emerald-foreground"
                  : "text-muted-foreground",
                "icon-size",
              )}
            />
          </Button>
        </div>
      </>
    ) : (
      <></>
    );
  }, [
    data,
    deleteNode,
    takeSnapshot,
    setNode,
    showNode,
    handleUpdateCode,
    isOutdated,
    isRetired,
    isUserEdited,
    selected,
    shortcuts,
    editNameDescription,
    hasChangedNodeDescription,
    toggleEditNameDescription,
    selectedNodesCount,
    rightClickedNodeId,
    isReadOnly,
    isFlowLocked,
  ]);
  useEffect(() => {
    if (hiddenOutputs && hiddenOutputs.length === 0) {
      setShowHiddenOutputs(false);
    }
  }, [hiddenOutputs]);

  const memoizedOnUpdateNode = useCallback(
    () => handleUpdateCode(true),
    [handleUpdateCode],
  );
  const memoizedSetDismissAll = useCallback(() => {
    if (isReadOnly) return;
    addDismissedNodes([data.id]);
    setNode(data.id, (old) => {
      const newNode = cloneDeep(old);
      (newNode.data as NodeDataType).node!.edited = true;
      return newNode;
    });
  }, [addDismissedNodes, data.id, isReadOnly, setNode]);

  const memoizedSetDismissAllLegacy = useCallback(() => {
    if (!isReadOnly) addDismissedNodesLegacy([data.id]);
  }, [addDismissedNodesLegacy, data.id, isReadOnly]);

  return (
    <div className={cn(shouldShowUpdateComponent ? "relative -mt-10" : "")}>
      <div
        className={cn(
          borderColor,
          showNode ? "w-80" : `w-48`,
          "generic-node-div group/node relative rounded-xl border shadow-sm hover:shadow-md",
          !hasOutputs && "pb-4",
          isAgentTouched && "agent-touched-node",
        )}
        data-agent-touched={isAgentTouched || undefined}
        style={
          outlineAuthor
            ? {
                outline: `2px solid ${authorColor(outlineAuthor.id)}`,
                outlineOffset: 3,
              }
            : undefined
        }
        data-live-change={liveAuthor && !historyChange ? "node" : undefined}
        data-history-change={
          historyChange ? (historyChange.added ? "added" : "edited") : undefined
        }
      >
        {isAgentTouched && (
          <div
            data-testid="agent-touched-badge"
            className="agent-touched-badge absolute -top-5 right-4 z-10 rounded-t-md px-2 py-0.5 text-xs font-semibold text-black dark:text-white"
          >
            {t("agentActivity.badge")}
          </div>
        )}
        {liveAuthor && !historyChange && <LiveEditLabel actor={liveAuthor} />}
        {historyChange && (
          <NodeHistoryChange
            change={historyChange}
            template={data.node?.template}
          />
        )}
        {openUpdateModal && !isReadOnly && (
          <UpdateComponentModal
            open={openUpdateModal}
            setOpen={setOpenUpdateModal}
            onUpdateNode={memoizedOnUpdateNode}
            components={componentUpdate ? [componentUpdate] : []}
          />
        )}
        {memoizedNodeToolbarComponent}
        {shouldShowUpdateComponent ? (
          <NodeUpdateComponent
            hasBreakingChange={hasBreakingChange}
            customized={isUserEdited}
            blocked={isBlocked && blockedIsFatal}
            blockedByCatalogPolicy={
              // Restricted mode blocks every unknown code-bearing node on its
              // own, so it stays the stated cause; the policy is only named
              // when it is both in force and names this component.
              isBlocked && allowCustomComponents && blockedByPolicy
            }
            showNode={showNode}
            handleUpdateCode={() =>
              void handleUpdateCode().catch(() => undefined)
            }
            loadingUpdate={loadingUpdate}
            setDismissAll={memoizedSetDismissAll}
            dismissed={dismissAll}
            isRequired={!allowCustomComponents}
            disabled={isReadOnly}
          />
        ) : shouldShowLegacyComponent ? (
          <NodeLegacyComponent
            legacy={data.node?.legacy}
            replacement={
              isRetired ? componentUpdate?.replacement : data.node?.replacement
            }
            retiredIn={isRetired ? retiredIn : undefined}
            setDismissAll={memoizedSetDismissAllLegacy}
            disabled={isReadOnly}
          />
        ) : (
          <></>
        )}

        <div
          data-testid={`${data.id}-main-node`}
          className={cn(
            "grid text-wrap leading-5",
            showNode ? "border-b" : "relative",
          )}
        >
          <div
            data-testid={"div-generic-node"}
            className={cn(
              "flex w-full flex-1 items-center justify-between gap-2 overflow-hidden px-4 py-3",
            )}
          >
            <div
              className="flex-max-width items-center overflow-hidden"
              data-testid="generic-node-title-arrangement"
            >
              <MemoizedNodeIcon
                dataType={data.type}
                icon={data.node?.icon}
                isGroup={!!data.node?.flow}
              />
              <div className="ml-3 flex flex-1 overflow-hidden">
                <MemoizedNodeName
                  display_name={data.node?.display_name}
                  nodeId={data.id}
                  selected={selected}
                  showNode={showNode}
                  beta={data.node?.beta || false}
                  legacy={
                    data.node?.legacy ||
                    (data.node?.replacement?.length ?? 0) > 0
                  }
                  editNameDescription={editNameDescription}
                  toggleEditNameDescription={toggleEditNameDescription}
                  setHasChangedNodeDescription={setHasChangedNodeDescription}
                />
              </div>
            </div>
            {!showNode && (
              <>
                <div data-testid={`${showNode ? "show" : "hide"}-node-content`}>
                  <MemoizedRenderInputParameters
                    data={data}
                    types={types}
                    isToolMode={isToolMode}
                    showNode={showNode}
                    shownOutputs={shownOutputs}
                    showHiddenOutputs={showHiddenOutputs}
                  />
                  <MemoizedNodeOutputs
                    outputs={shownOutputs ?? []}
                    keyPrefix="render-outputs"
                    data={data}
                    types={types}
                    selected={selected ?? false}
                    showNode={showNode}
                    isToolMode={isToolMode}
                    showHiddenOutputs={showHiddenOutputs}
                    selectedOutput={selectedOutput}
                    handleSelectOutput={handleSelectOutput}
                  />
                </div>
              </>
            )}
            <MemoizedNodeStatus
              data={data}
              frozen={data.node?.frozen}
              showNode={showNode}
              display_name={data.node?.display_name}
              nodeId={data.id}
              selected={selected}
              setBorderColor={setBorderColor}
              buildStatus={buildStatus}
              dismissAll={dismissAll}
              isOutdated={isOutdated}
              isUserEdited={isUserEdited}
              isBreakingChange={hasBreakingChange}
              getValidationStatus={getValidationStatus}
            />
          </div>
          {showNode && (hasDescription || editNameDescription) && (
            <div className="px-4 pb-3">
              <MemoizedNodeDescription
                description={data.node?.description}
                charLimit={1000}
                mdClassName={"dark:prose-invert"}
                nodeId={data.id}
                selected={selected}
                editNameDescription={editNameDescription}
                setEditNameDescription={set}
                setHasChangedNodeDescription={setHasChangedNodeDescription}
                readOnly={isReadOnly}
              />
            </div>
          )}
        </div>
        {showNode && data.node?.template && (
          <div
            className="nopan nodelete nodrag noflow relative cursor-auto"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <>
              <MemoizedRenderInputParameters
                data={data}
                types={types}
                isToolMode={isToolMode}
                showNode={showNode}
                shownOutputs={shownOutputs}
                showHiddenOutputs={showHiddenOutputs}
              />{" "}
              {ENABLE_TRIGGERS && isTriggerComponent(data.node, data.type) && (
                <TriggerNodeControls nodeId={data.id} />
              )}
              <div
                className={classNames(
                  Object.keys(data.node.template).length < 1 ? "hidden" : "",
                  "flex-max-width justify-center",
                )}
              >
                {" "}
              </div>
              <MemoizedNodeOutputs
                outputs={shownOutputs}
                keyPrefix={"shown"}
                data={data}
                types={types}
                selected={selected ?? false}
                showNode={showNode}
                isToolMode={isToolMode}
                showHiddenOutputs={showHiddenOutputs}
                selectedOutput={selectedOutput}
                handleSelectOutput={handleSelectOutput}
                hasExistingHiddenOutputs={
                  !!hiddenOutputs && hiddenOutputs.length > 0
                }
              />
              <MemoizedNodeOutputs
                outputs={hiddenOutputs}
                keyPrefix="hidden"
                data={data}
                types={types}
                selected={selected ?? false}
                showNode={showNode}
                isToolMode={isToolMode}
                showHiddenOutputs={true}
                selectedOutput={selectedOutput}
                handleSelectOutput={handleSelectOutput}
              />
            </>
          </div>
        )}
      </div>
    </div>
  );
}

export default memo(GenericNode);
