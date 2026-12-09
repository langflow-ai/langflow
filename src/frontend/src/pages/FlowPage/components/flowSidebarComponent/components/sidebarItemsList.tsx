import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { isBlockedByCatalogPolicy } from "@/CustomNodes/helpers/check-code-validity";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import useFlowStore from "@/stores/flowStore";
import { useUtilityStore } from "@/stores/utilityStore";
import {
  getPresentComponentTypes,
  placementKeysOf,
} from "@/utils/componentConstraints";
import { isTriggerComponent } from "@/utils/trigger-component";
import { removeCountFromString } from "@/utils/utils";
import { TOOLTIP_MESSAGES } from "../helpers/constants";
import { disableItem } from "../helpers/disable-item";
import { getBundleComponentLabel } from "../helpers/get-bundle-component-label";
import { getConnectionHint } from "../helpers/get-connection-hint";
import { getDisabledTooltip } from "../helpers/get-disabled-tooltip";
import { useSidebarIntegrationAvailability } from "../hooks/useSidebarIntegrationAvailability";
import SidebarDraggableComponent from "./sidebarDraggableComponent";

const SidebarItemsList = ({
  item,
  bundleDisplayName = "",
  dataFilter,
  nodeColors,
  onDragStart,
  sensitiveSort,
}) => {
  // An administrator's catalog policy refuses these server side, so offering
  // the affordance only lets a user build a flow that cannot save or run. The
  // same set gates the node banner, so the palette and the canvas agree.
  const blockedComponentTypes = useUtilityStore(
    (state) => state.blockedComponentTypes,
  );
  const { t } = useTranslation();
  // Every list shares one catalog read, so a builder sees which components
  // still need a connection without opening each one.
  const { available } = useSidebarIntegrationAvailability();

  return (
    <div className="flex flex-col gap-1 py-1">
      {Object.keys(dataFilter[item.name])
        .sort((a, b) => {
          const itemA = dataFilter[item.name][a];
          const itemB = dataFilter[item.name][b];

          // Sort by priority if available
          if (itemA.priority !== undefined || itemB.priority !== undefined) {
            const priorityA = itemA.priority ?? Number.MAX_SAFE_INTEGER;
            const priorityB = itemB.priority ?? Number.MAX_SAFE_INTEGER;
            if (priorityA !== priorityB) {
              return priorityA - priorityB;
            }
          }

          // Otherwise use the existing sorting logic
          return itemA.score && itemB.score
            ? itemA.score - itemB.score
            : sensitiveSort(itemA.display_name, itemB.display_name);
        })
        .map((SBItemName) => {
          const currentItem = dataFilter[item.name][SBItemName];
          const paletteLabel = bundleDisplayName
            ? getBundleComponentLabel(
                bundleDisplayName,
                currentItem.display_name,
              )
            : undefined;
          if (SBItemName === "MCPTools") {
            return null;
          }
          const hint = getConnectionHint(currentItem, available);
          const connectionHint = hint
            ? t("sidebar.integration.needsConnection", {
                provider: hint.providerName,
              })
            : undefined;

          // Constrained placement: these read the canvas to disable themselves.
          if (
            SBItemName === "ChatInput" ||
            SBItemName === "Webhook" ||
            isTriggerComponent(currentItem)
          ) {
            return (
              <UniqueInputsDraggableComponent
                key={SBItemName}
                item={item}
                currentItem={currentItem}
                SBItemName={SBItemName}
                onDragStart={onDragStart}
                nodeColors={nodeColors}
                blockedComponentTypes={blockedComponentTypes}
                paletteLabel={paletteLabel}
                connectionHint={connectionHint}
              />
            );
          }

          const isBlocked = isBlockedByCatalogPolicy(
            blockedComponentTypes,
            removeCountFromString(SBItemName),
          );
          return (
            <ShadTooltip
              content={currentItem.display_name}
              side="right"
              key={SBItemName}
            >
              <SidebarDraggableComponent
                sectionName={item.name}
                apiClass={currentItem}
                icon={currentItem.icon ?? item.icon ?? "Unknown"}
                onDragStart={(event) =>
                  onDragStart(event, {
                    type: removeCountFromString(SBItemName),
                    node: currentItem,
                  })
                }
                color={nodeColors[item.name]}
                itemName={SBItemName}
                error={!!currentItem.error}
                display_name={currentItem.display_name}
                paletteLabel={paletteLabel}
                official={currentItem.official !== false}
                beta={currentItem.beta ?? false}
                legacy={currentItem.legacy ?? false}
                disabled={isBlocked}
                disabledTooltip={
                  isBlocked ? TOOLTIP_MESSAGES.BLOCKED_BY_CATALOG_POLICY : ""
                }
                connectionHint={isBlocked ? undefined : connectionHint}
              />
            </ShadTooltip>
          );
        })}
    </div>
  );
};

export default SidebarItemsList;

const UniqueInputsDraggableComponent = ({
  item,
  currentItem,
  SBItemName,
  onDragStart,
  nodeColors,
  blockedComponentTypes,
  paletteLabel,
  connectionHint,
}) => {
  const nodes = useFlowStore((state) => state.nodes);
  const presentComponentTypes = useMemo(
    () => getPresentComponentTypes(nodes),
    [nodes],
  );
  // A catalog block outranks a placement constraint: the placement reason
  // ("already added") would tell the user to remove a node and try again, which
  // can never work for a component the policy refuses outright.
  const isBlocked = isBlockedByCatalogPolicy(
    blockedComponentTypes,
    removeCountFromString(SBItemName),
  );
  const candidate = placementKeysOf(SBItemName, currentItem);
  const isPlacementBlocked = disableItem(candidate, presentComponentTypes);
  const isDisabled = isBlocked || isPlacementBlocked;

  return (
    <ShadTooltip
      content={currentItem.display_name}
      side="right"
      key={SBItemName}
    >
      <SidebarDraggableComponent
        sectionName={item.name}
        apiClass={currentItem}
        icon={currentItem.icon ?? item.icon ?? "Unknown"}
        onDragStart={(event) =>
          onDragStart(event, {
            type: removeCountFromString(SBItemName),
            node: currentItem,
          })
        }
        color={nodeColors[item.name]}
        itemName={SBItemName}
        error={!!currentItem.error}
        display_name={currentItem.display_name}
        paletteLabel={paletteLabel}
        official={currentItem.official !== false}
        beta={currentItem.beta ?? false}
        legacy={currentItem.legacy ?? false}
        disabled={isDisabled}
        disabledTooltip={
          isBlocked
            ? TOOLTIP_MESSAGES.BLOCKED_BY_CATALOG_POLICY
            : getDisabledTooltip(candidate, presentComponentTypes)
        }
        // A trigger keeps its lightning marker as its only trigger indicator;
        // the connection hint is a separate note and yields to any reason the
        // row cannot be added at all.
        connectionHint={isDisabled ? undefined : connectionHint}
      />
    </ShadTooltip>
  );
};
