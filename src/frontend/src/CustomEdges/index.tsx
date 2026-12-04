import {
  BaseEdge,
  EdgeLabelRenderer,
  type EdgeProps,
  getBezierPath,
  Position,
} from "@xyflow/react";
import { type CSSProperties, memo, useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";
import IconComponent from "@/components/common/genericIconComponent";
import EdgeFieldMappingLabel from "@/components/core/fieldMapping/EdgeFieldMappingLabel";
import { resolveEdgeFieldMapping } from "@/components/core/fieldMapping/resolve-field-mapping";
import {
  useFieldMappingDetails,
  useIsCanvasLocked,
} from "@/components/core/fieldMapping/use-field-mapping-details";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger,
} from "@/components/ui/context-menu";
import { useEdgeChange } from "@/hooks/use-history-changes";
import { useLiveHighlight } from "@/multiplayer/use-live-highlight";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { authorColor } from "@/utils/author-color";
import { withFieldMapping } from "@/utils/field-mapping";
import { scapeJSONParse } from "@/utils/reactflowUtils";

const UNRECOGNIZED_DOM_PROPS = [
  "targetPosition",
  "sourcePosition",
  "pathOptions",
];

export const DefaultEdge = memo(function DefaultEdge({
  sourceHandleId,
  source,
  sourceX,
  sourceY,
  target,
  targetHandleId,
  targetX,
  targetY,
  ...props
}: EdgeProps) {
  const { t } = useTranslation();
  const getNode = useFlowStore((state) => state.getNode);
  const edges = useFlowStore((state) => state.edges);
  const setEdges = useFlowStore((state) => state.setEdges);
  // Who added this edge, while a point in history is previewed.
  const addedBy = useEdgeChange(props.id);
  const liveAuthor = useLiveHighlight("edge", props.id);
  const edgeAuthor = addedBy ?? liveAuthor;

  const sourceNode = getNode(source);
  const targetNode = getNode(target);

  const targetHandleObject = scapeJSONParse(targetHandleId!);

  const edge = useFlowStore(
    useCallback(
      (state) => state.edges.find((candidate) => candidate.id === props.id),
      [props.id],
    ),
  );
  const mappingDetails = useFieldMappingDetails(edge);
  // An unmapped edge from a JSON or Table output into an input that can take
  // one field offers "Map a field" too.
  const canMapField = useMemo(
    () =>
      !!edge &&
      !mappingDetails &&
      !edge.data?.fieldMapping &&
      resolveEdgeFieldMapping(
        edge,
        [sourceNode, targetNode].filter(
          (node): node is NonNullable<typeof node> => node !== undefined,
        ),
      ) !== null,
    [edge, mappingDetails, sourceNode, targetNode],
  );
  const isLocked = useIsCanvasLocked();
  const openFieldMapping = useFieldMappingStore(
    (state) => state.openFieldMapping,
  );
  const takeSnapshot = useFlowsManagerStore((state) => state.takeSnapshot);

  const sourceXNew =
    (sourceNode?.position.x ?? 0) + (sourceNode?.measured?.width ?? 0) + 7;
  const targetXNew = (targetNode?.position.x ?? 0) - 7;

  const distance = 200 + 0.1 * ((sourceXNew - targetXNew) / 2);

  const zeroOnNegative =
    (1 +
      (1 - Math.exp(-0.01 * Math.abs(sourceXNew - targetXNew))) *
        (sourceXNew - targetXNew >= 0 ? 1 : -1)) /
    2;

  const distanceY =
    200 -
    200 * (1 - zeroOnNegative) +
    0.3 * Math.abs(targetY - sourceY) * zeroOnNegative;

  const sourceDistanceY =
    200 -
    200 * (1 - zeroOnNegative) +
    0.3 * Math.abs(sourceY - targetY) * zeroOnNegative;

  const targetYNew = targetY + 1;
  const sourceYNew = sourceY + 1;

  const edgePathLoop = `M ${sourceXNew} ${sourceYNew} C ${sourceXNew + distance} ${sourceYNew + sourceDistanceY}, ${targetXNew - distance} ${targetYNew + distanceY}, ${targetXNew} ${targetYNew}`;

  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX: sourceXNew,
    sourceY: sourceYNew,
    sourcePosition: Position.Right,
    targetPosition: Position.Left,
    targetX: targetXNew,
    targetY: targetYNew,
  });

  const { animated, selectable, deletable, selected, ...domSafeProps } = props;

  //Remove unrecognized DOM props
  UNRECOGNIZED_DOM_PROPS.forEach((prop) => {
    if (prop in domSafeProps) {
      delete domSafeProps[prop];
    }
  });

  return (
    <>
      <BaseEdge
        path={targetHandleObject.output_types ? edgePathLoop : edgePath}
        strokeDasharray={targetHandleObject.output_types ? "5 5" : "0"}
        {...domSafeProps}
        {...(edgeAuthor && {
          className: "history-changed",
          style: {
            ...domSafeProps.style,
            "--history-author": authorColor(edgeAuthor.id),
          } as CSSProperties,
        })}
        data-live-change={liveAuthor && !addedBy ? "edge" : undefined}
        {...(liveAuthor &&
          !addedBy && {
            "aria-label": t("multiplayer.editedBy", {
              name: liveAuthor.username ?? t("flowHistory.unknownAuthor"),
            }),
          })}
        data-animated={animated ? "true" : "false"}
        data-selectable={selectable ? "true" : "false"}
        data-deletable={deletable ? "true" : "false"}
        data-selected={selected ? "true" : "false"}
      />

      <ContextMenu>
        <ContextMenuTrigger asChild>
          <path
            className="react-flow__edge-interaction"
            d={targetHandleObject.output_types ? edgePathLoop : edgePath}
            strokeOpacity={0}
            strokeWidth={20}
            fill="none"
            data-testid={`edge-context-menu-trigger`}
          />
        </ContextMenuTrigger>
        <ContextMenuContent>
          {!isLocked && (mappingDetails || canMapField) && (
            <ContextMenuItem
              onClick={() =>
                openFieldMapping({ mode: "edit", edgeId: props.id })
              }
              data-testid="context-menu-item-field-mapping"
            >
              <IconComponent name="Braces" className="size-3.5 text-inherit" />
              <span className="text-xs">
                {mappingDetails
                  ? t("fieldMapping.action.edit")
                  : t("fieldMapping.action.mapField")}
              </span>
            </ContextMenuItem>
          )}
          {!isLocked && mappingDetails?.typesMatch && (
            <ContextMenuItem
              onClick={() => {
                takeSnapshot();
                setEdges(
                  edges.map((candidate) =>
                    candidate.id === props.id
                      ? withFieldMapping(candidate, null)
                      : candidate,
                  ),
                );
              }}
              data-testid="context-menu-item-whole-output"
            >
              <IconComponent
                name="Workflow"
                className="size-3.5 text-inherit"
              />
              <span className="text-xs">
                {t("fieldMapping.action.wholeOutput")}
              </span>
            </ContextMenuItem>
          )}
          <ContextMenuItem
            variant="destructive"
            onClick={() => {
              const newEdges = edges.filter((edge) => edge.id !== props.id);
              setEdges(newEdges);
            }}
            data-testid="context-menu-item-destructive"
          >
            <IconComponent name="Trash2" className="size-3.5 text-inherit" />
            <span className="text-xs">{t("nodeToolbar.delete")}</span>
          </ContextMenuItem>
        </ContextMenuContent>
      </ContextMenu>
      {mappingDetails && (
        <EdgeLabelRenderer>
          <EdgeFieldMappingLabel
            edgeId={props.id}
            details={mappingDetails}
            isLocked={isLocked}
            x={labelX}
            y={labelY}
          />
        </EdgeLabelRenderer>
      )}
    </>
  );
});
