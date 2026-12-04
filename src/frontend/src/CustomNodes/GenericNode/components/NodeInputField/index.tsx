import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useShallow } from "zustand/react/shallow";
import useHandleNodeClass from "@/CustomNodes/hooks/use-handle-node-class";
import { classNameFromType } from "@/CustomNodes/utils/class-name-from-type";
import MapFieldButton from "@/components/core/fieldMapping/MapFieldButton";
import MappedFieldChip from "@/components/core/fieldMapping/MappedFieldChip";
import { findMappedEdge } from "@/components/core/fieldMapping/resolve-field-mapping";
import { useIsCanvasLocked } from "@/components/core/fieldMapping/use-field-mapping-details";
import { ActionPickerAddButton } from "@/components/core/parameterRenderComponent/components/actionPickerComponent/AddButton";
import { ActionPickerAddingContext } from "@/components/core/parameterRenderComponent/components/actionPickerComponent/addingContext";
import type { NodeInfoType } from "@/components/core/parameterRenderComponent/types";
import { usePostTemplateValue } from "@/controllers/API/queries/nodes/use-post-template-value";
import {
  CustomParameterComponent,
  CustomParameterLabel,
  getCustomParameterTitle,
} from "@/customization/components/custom-parameter";
import { useFieldChange } from "@/hooks/use-history-changes";
import { useIsAutoLogin } from "@/hooks/use-is-auto-login";
import { useLiveHighlight } from "@/multiplayer/use-live-highlight";
import useAuthStore from "@/stores/authStore";
import { authorColor } from "@/utils/author-color";
import { getMappingTargetKinds } from "@/utils/field-mapping";
import { cn } from "@/utils/utils";
import { default as IconComponent } from "../../../../components/common/genericIconComponent";
import ShadTooltip from "../../../../components/common/shadTooltipComponent";
import {
  FLEX_VIEW_TYPES,
  ICON_STROKE_WIDTH,
} from "../../../../constants/constants";
import useFlowStore from "../../../../stores/flowStore";
import { useTypesStore } from "../../../../stores/typesStore";
import type { NodeInputFieldComponentType } from "../../../../types/components";
import useFetchDataOnMount from "../../../hooks/use-fetch-data-on-mount";
import useHandleOnNewValue from "../../../hooks/use-handle-new-value";
import HandleRenderComponent from "../handleRenderComponent";
import NodeInputInfo from "../NodeInputInfo";

export default function NodeInputField({
  id,
  data,
  tooltipTitle,
  title,
  colors,
  type,
  name = "",
  required = false,
  optionalHandle = null,
  lastInput = false,
  info = "",
  proxy,
  showNode,
  colorName,
  isToolMode = false,
  isPrimaryInput = false,
  displayHandle = false,
  minimizedHandleTop,
}: NodeInputFieldComponentType): JSX.Element {
  const { t } = useTranslation();
  const ref = useRef<HTMLDivElement>(null);
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const isAutoLogin = useIsAutoLogin();
  const shouldDisplayApiKey = isAuthenticated && !isAutoLogin;

  const { currentFlowId, currentFlowName } = useFlowStore(
    useShallow((state) => ({
      currentFlowId: state.currentFlow?.id,
      currentFlowName: state.currentFlow?.name,
    })),
  );

  const myData = useTypesStore((state) => state.data);
  const postTemplateValue = usePostTemplateValue({
    node: data.node!,
    nodeId: data.id,
    parameterId: name,
  });
  const setFilterEdge = useFlowStore((state) => state.setFilterEdge);
  // Only a field that receives one mapped field renders the path chip.
  const hasFieldMapping = useFlowStore(
    useCallback(
      (state) => findMappedEdge(state.edges, data.id, name) !== undefined,
      [data.id, name],
    ),
  );
  const isCanvasLocked = useIsCanvasLocked();
  const fieldTemplate = data.node?.template[name];
  const nodeToolMode = Boolean(data.node?.tool_mode);
  // A text, number, or true or false field has no handle, so it offers
  // "Map a field" to receive one field of another component's output. Once
  // mapped, it shows a handle and the path chip instead.
  const canMapWithoutHandle = useMemo(
    () =>
      !displayHandle &&
      getMappingTargetKinds(fieldTemplate, nodeToolMode).length > 0,
    [displayHandle, fieldTemplate, nodeToolMode],
  );
  // Who last edited this field, while a point in history is previewed.
  const changedBy = useFieldChange(data.id, name);
  const liveAuthor = useLiveHighlight("node", data.id, name);
  const fieldAuthor = changedBy ?? liveAuthor;
  const { handleNodeClass, applyNodeClassFromRefresh } = useHandleNodeClass(
    data.id,
  );

  const { handleOnNewValue } = useHandleOnNewValue({
    node: data.node!,
    nodeId: data.id,
    name,
  });

  const [isAddingAction, setIsAddingAction] = useState(false);
  const addingContextValue = useMemo(
    () => ({
      isAdding: isAddingAction,
      startAdding: () => setIsAddingAction(true),
      stopAdding: () => setIsAddingAction(false),
    }),
    [isAddingAction],
  );

  const nodeInformationMetadata: NodeInfoType = useMemo(() => {
    return {
      flowId: currentFlowId ?? "",
      nodeType: data?.type?.toLowerCase() ?? "",
      flowName: currentFlowName ?? "",
      isAuth: shouldDisplayApiKey!,
      variableName: name,
    };
  }, [data?.node?.id, shouldDisplayApiKey, name]);

  useFetchDataOnMount(
    data.node!,
    data.id,
    applyNodeClassFromRefresh,
    name,
    postTemplateValue,
  );

  useEffect(() => {
    if (optionalHandle && optionalHandle.length === 0) {
      optionalHandle = null;
    }
  }, [optionalHandle]);

  const isFlexView = FLEX_VIEW_TYPES.includes(type ?? "");

  const labelId = `node-${data.id}-field-${name}-label`;

  const Handle = (
    <HandleRenderComponent
      left={true}
      tooltipTitle={tooltipTitle}
      proxy={proxy}
      id={id}
      title={title}
      myData={myData}
      colors={colors}
      setFilterEdge={setFilterEdge}
      showNode={showNode}
      testIdComplement={`${classNameFromType(
        data?.type ?? "",
      ).toLowerCase()}-${showNode ? "shownode" : "noshownode"}`}
      nodeId={data.id}
      colorName={colorName}
      minimizedHandleTop={minimizedHandleTop}
    />
  );

  // LE-1810 (T8): a minimized node renders every input handle, not only the
  // primary one.
  return !showNode && displayHandle ? (
    Handle
  ) : (
    <div
      ref={ref}
      className={cn(
        "relative flex min-h-10 w-full flex-wrap items-center justify-between px-5 py-2",
        lastInput ? "rounded-b-[0.69rem] pb-5" : "",
        isToolMode && "bg-primary/10",
        (name === "code" && type === "code") || (name.includes("code") && proxy)
          ? "hidden"
          : "",
        // Hide the entire field if showNode is false (but still render it for hooks to execute)
        !showNode && "hidden",
      )}
      style={
        fieldAuthor
          ? {
              backgroundColor: authorColor(fieldAuthor.id, 0.1),
              boxShadow: `inset 3px 0 0 ${authorColor(fieldAuthor.id)}`,
            }
          : undefined
      }
      data-live-change={liveAuthor && !changedBy ? "field" : undefined}
      title={
        liveAuthor && !changedBy
          ? t("multiplayer.editedBy", {
              name: liveAuthor.username ?? t("flowHistory.unknownAuthor"),
            })
          : undefined
      }
      data-history-change={changedBy ? "edited" : undefined}
    >
      {displayHandle && showNode && Handle}
      <div
        className={cn(
          "flex w-full flex-col gap-2",
          isFlexView ? "flex-row" : "flex-col",
        )}
      >
        <div className="flex w-full items-center justify-between text-sm">
          <div className="flex w-full items-center truncate">
            {proxy ? (
              <ShadTooltip content={<span>{proxy.id}</span>}>
                {
                  <span>
                    {getCustomParameterTitle({
                      title,
                      nodeId: data.id,
                      isFlexView,
                      required,
                      labelId,
                      requiredText: t("field.required"),
                    })}
                  </span>
                }
              </ShadTooltip>
            ) : (
              <span className="text-sm font-medium">
                {getCustomParameterTitle({
                  title,
                  nodeId: data.id,
                  isFlexView,
                  required,
                  labelId,
                  requiredText: t("field.required"),
                })}
              </span>
            )}
            {info !== "" && (
              <ShadTooltip content={<NodeInputInfo info={info} />}>
                <div className="cursor-help">
                  <IconComponent
                    name="Info"
                    strokeWidth={ICON_STROKE_WIDTH}
                    className="ml-1 h-3 w-3 text-placeholder"
                  />
                </div>
              </ShadTooltip>
            )}
            {canMapWithoutHandle && !hasFieldMapping && !isCanvasLocked && (
              <MapFieldButton
                nodeId={data.id}
                fieldName={name}
                fieldLabel={title}
              />
            )}
          </div>
          <CustomParameterLabel
            name={name}
            nodeId={data.id}
            templateValue={data.node?.template[name]}
            nodeClass={data.node!}
          />
          {data.node?.template[name]?.type === "actionPicker" && (
            <ActionPickerAddButton
              testId={name}
              onClick={() => setIsAddingAction(true)}
            />
          )}
        </div>

        {hasFieldMapping && (
          <MappedFieldChip nodeId={data.id} fieldName={name} />
        )}

        {data.node?.template[name] !== undefined && (
          <ActionPickerAddingContext.Provider value={addingContextValue}>
            <CustomParameterComponent
              handleOnNewValue={handleOnNewValue}
              name={name}
              nodeId={data.id}
              inputId={id}
              templateData={data.node?.template[name]!}
              templateValue={data.node?.template[name].value ?? ""}
              editNode={false}
              inspectionPanel={false}
              handleNodeClass={handleNodeClass}
              showParameter={true}
              nodeClass={data.node!}
              placeholder={
                isToolMode
                  ? t("input.toolsetPlaceholder")
                  : data.node?.template[name].placeholder
              }
              isToolMode={isToolMode}
              nodeInformationMetadata={nodeInformationMetadata}
              proxy={proxy}
              ariaLabelledBy={labelId}
            />
          </ActionPickerAddingContext.Provider>
        )}
      </div>
    </div>
  );
}
