import { EdgeLabelRenderer } from "@xyflow/react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import IconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverAnchor,
  PopoverContent,
} from "@/components/ui/popover";
import { useIsFlowReadOnly } from "@/contexts/permissionsContext";
import useAutoConvertStore from "@/stores/autoConvertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useTypesStore } from "@/stores/typesStore";
import type { AllNodeType, ConvertibleType } from "@/types/flow";
import {
  insertTypeConvert,
  TYPE_CONVERT_COMPONENT,
} from "@/utils/insert-type-convert";
import { nodeColorsName } from "@/utils/styleUtils";

/** Whether a card hides the point x, y. An unselected note paints below the edges. */
function isCovered(nodes: AllNodeType[], x: number, y: number): boolean {
  return nodes.some((node) => {
    if (node.type === "noteNode" && !node.selected) return false;
    const { width = 0, height = 0 } = node.measured ?? {};
    const left = x - node.position.x;
    const top = y - node.position.y;
    return left > 0 && left < width && top > 0 && top < height;
  });
}

const TypeLabel = ({ type }: { type: ConvertibleType }) => (
  <span className="flex items-center gap-2">
    <span
      aria-hidden="true"
      className="h-1.5 w-1.5 rounded-full"
      style={{ background: `hsl(var(--datatype-${nodeColorsName[type]}))` }}
    />
    {type}
  </span>
);

/** Marks an edge that converts its value, and explains the conversion. */
export default function AutoConvertBadge({
  edgeId,
  from,
  to,
  x,
  y,
  isHovered,
  onHoverChange,
}: {
  edgeId: string;
  from: ConvertibleType;
  to: ConvertibleType;
  x: number;
  y: number;
  /** Whether the pointer is over the connection, the badge, or the popover. */
  isHovered: boolean;
  onHoverChange: (hovered: boolean) => void;
}) {
  const { t } = useTranslation();
  const badgeRef = useRef<HTMLButtonElement>(null);
  const [isPinned, setIsPinned] = useState(false);

  const introSeen = useAutoConvertStore((state) => state.introSeen);
  const isIntroEdge = useAutoConvertStore(
    (state) => state.introEdgeId === edgeId,
  );
  // The explanation waits while a card hides the badge, or is being moved.
  const canShowIntro = useFlowStore(
    (state) =>
      !state.nodes.some((node) => node.dragging) &&
      !isCovered(state.nodes, x, y),
  );
  const isIntro = isIntroEdge && canShowIntro;
  const markIntroSeen = useAutoConvertStore((state) => state.markIntroSeen);
  const setIntroEdgeId = useAutoConvertStore((state) => state.setIntroEdgeId);

  const flowId = useFlowStore((state) => state.currentFlow?.id);
  const isFlowLocked = useFlowStore((state) => state.currentFlow?.locked);
  const isPermissionReadOnly = useIsFlowReadOnly(flowId);
  const template = useTypesStore(
    (state) => state.templates[TYPE_CONVERT_COMPONENT],
  );
  const canInsert = !isFlowLocked && !isPermissionReadOnly && !!template;

  const close = () => {
    setIsPinned(false);
    onHoverChange(false);
    if (isIntroEdge) setIntroEdgeId(null);
  };

  const handleGotIt = () => {
    markIntroSeen();
    close();
    badgeRef.current?.focus();
  };

  const handleInsert = () => {
    const { nodes, edges, setNodesAndEdges } = useFlowStore.getState();
    const next = insertTypeConvert(edgeId, nodes, edges, template);
    if (!next) return;
    useFlowsManagerStore.getState().takeSnapshot();
    close();
    setNodesAndEdges(next.nodes, next.edges);
  };

  return (
    <EdgeLabelRenderer>
      <Popover
        open={isPinned || isIntro || isHovered}
        onOpenChange={(open) => !open && close()}
      >
        <PopoverAnchor asChild>
          <button
            ref={badgeRef}
            type="button"
            aria-label={t("autoConvert.badgeAriaLabel", { from, to })}
            aria-haspopup="dialog"
            aria-expanded={isPinned || isIntro || isHovered}
            data-testid="auto-convert-badge"
            className="nodrag nopan pointer-events-auto absolute flex h-7 w-7 items-center justify-center rounded-full border border-border bg-muted text-foreground hover:bg-accent"
            style={{
              transform: `translate(-50%, -50%) translate(${x}px, ${y}px)`,
            }}
            onMouseEnter={() => onHoverChange(true)}
            onMouseLeave={() => onHoverChange(false)}
            onClick={() => (isPinned ? close() : setIsPinned(true))}
          >
            <IconComponent
              name="ArrowRightLeft"
              aria-hidden="true"
              className="h-3.5 w-3.5"
            />
          </button>
        </PopoverAnchor>
        <PopoverContent
          side="top"
          // The canvas pans by transform, which only this strategy follows.
          updatePositionStrategy="always"
          aria-label={t("autoConvert.title")}
          data-testid="auto-convert-popover"
          className="nowheel w-[300px] rounded-lg p-0 text-xs"
          onMouseEnter={() => onHoverChange(true)}
          onMouseLeave={() => onHoverChange(false)}
          // Hovering or connecting must not move focus. A click on the badge does.
          onOpenAutoFocus={(event) => !isPinned && event.preventDefault()}
          onCloseAutoFocus={(event) => event.preventDefault()}
          onEscapeKeyDown={() => isPinned && badgeRef.current?.focus()}
          onInteractOutside={(event) => {
            // The badge handles its own clicks.
            if (badgeRef.current?.contains(event.target as Node)) {
              event.preventDefault();
            }
          }}
        >
          <div className="flex flex-col gap-3 p-3">
            <span className="text-xxs font-medium uppercase tracking-wider text-muted-foreground">
              {t("autoConvert.title")}
            </span>
            <div className="flex items-center gap-2.5 text-sm font-medium">
              <TypeLabel type={from} />
              <IconComponent
                name="ArrowRightLeft"
                aria-hidden="true"
                className="h-3 w-3 text-muted-foreground"
              />
              <TypeLabel type={to} />
            </div>
            <p className="text-muted-foreground">
              {t(`autoConvert.describe.${from}To${to}`)}
            </p>
            {!introSeen && (
              <>
                <p className="border-t pt-3 text-muted-foreground">
                  {t("autoConvert.intro")}
                </p>
                <Button
                  variant="ghost"
                  size="xs"
                  ignoreTitleCase
                  className="w-fit"
                  data-testid="auto-convert-got-it"
                  onClick={handleGotIt}
                >
                  {t("autoConvert.gotIt")}
                </Button>
              </>
            )}
          </div>
          {canInsert && (
            <button
              type="button"
              data-testid="auto-convert-insert"
              className="flex w-full items-center gap-3 rounded-b-lg border-t px-3 py-2.5 text-left font-medium hover:bg-accent"
              onClick={handleInsert}
            >
              <IconComponent
                name="Plus"
                aria-hidden="true"
                className="h-3.5 w-3.5 text-muted-foreground"
              />
              {t("autoConvert.insert")}
            </button>
          )}
        </PopoverContent>
      </Popover>
    </EdgeLabelRenderer>
  );
}
