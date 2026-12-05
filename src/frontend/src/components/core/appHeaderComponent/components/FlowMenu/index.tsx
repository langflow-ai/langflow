import { memo, useMemo, useRef, useState } from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { useTranslation } from "react-i18next";
import { useShallow } from "zustand/react/shallow";
import IconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import FlowSettingsComponent from "@/components/core/flowSettingsComponent";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverAnchor,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useIsFlowReadOnly } from "@/contexts/permissionsContext";
import { useGetRefreshFlowsQuery } from "@/controllers/API/queries/flows/use-get-refresh-flows-query";
import { useGetFoldersQuery } from "@/controllers/API/queries/folders/use-get-folders";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { handleBlockedSave } from "@/hooks/flows/handle-blocked-save";
import useSaveFlow from "@/hooks/flows/use-save-flow";
import { useUnsavedChanges } from "@/hooks/use-unsaved-changes";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useShortcutsStore } from "@/stores/shortcuts";
import { uiLocale } from "@/utils/format-date";
import { getProjectDisplayName } from "@/utils/project-display-name";
import { swatchColors } from "@/utils/styleUtils";
import { cn, getNumberFromString } from "@/utils/utils";

const headerTriggerFocusClass =
  "focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background";

export const MenuBar = memo((): JSX.Element => {
  const { t } = useTranslation();
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const saveLoading = useFlowsManagerStore((state) => state.saveLoading);
  const [openSettings, setOpenSettings] = useState(false);
  const navigate = useCustomNavigate();
  const isBuilding = useFlowStore((state) => state.isBuilding);
  const saveFlow = useSaveFlow();
  const autoSaving = useFlowsManagerStore((state) => state.autoSaving);
  const {
    currentFlowName,
    currentFlowId,
    currentFlowFolderId,
    currentFlowIcon,
    currentFlowGradient,
  } = useFlowStore(
    useShallow((state) => ({
      currentFlowName: state.currentFlow?.name,
      currentFlowId: state.currentFlow?.id,
      currentFlowFolderId: state.currentFlow?.folder_id,
      currentFlowIcon: state.currentFlow?.icon,
      currentFlowGradient: state.currentFlow?.gradient,
    })),
  );
  const { updated_at: updatedAt } = useFlowsManagerStore(
    useShallow((state) => ({
      updated_at: state.currentFlow?.updated_at,
    })),
  );
  const onFlowPage = useFlowStore((state) => state.onFlowPage);
  const measureRef = useRef<HTMLSpanElement>(null);
  const changesNotSaved = useUnsavedChanges();
  const isReadOnly = useIsFlowReadOnly(currentFlowId);

  const { data: folders, isFetched: isFoldersFetched } = useGetFoldersQuery();

  useGetRefreshFlowsQuery(
    {
      get_all: true,
      header_flows: true,
    },
    { enabled: isFoldersFetched },
  );

  const currentFolder = useMemo(
    () => folders?.find((f) => f.id === currentFlowFolderId),
    [folders, currentFlowFolderId],
  );

  const handleSave = () => {
    if (!onFlowPage || isReadOnly) return;
    saveFlow()
      .then(() => {
        setSuccessData({ title: t("flow.savedSuccessfully") });
      })
      .catch((error) => {
        // Announcing success over a save that was never attempted is how someone
        // walks away from a conflict believing their work is on the server.
        handleBlockedSave(error, { announce: true });
      });
  };

  const changes = useShortcutsStore((state) => state.changesSave);
  useHotkeys(changes, handleSave, { preventDefault: true });

  const swatchIndex =
    (currentFlowGradient && !isNaN(parseInt(currentFlowGradient))
      ? parseInt(currentFlowGradient)
      : getNumberFromString(currentFlowGradient ?? currentFlowId ?? "")) %
    swatchColors.length;
  const flowDetailsLabel = t("flow.editDetailsAndSettings", {
    flowName: currentFlowName || t("flow.untitledFlow"),
  });

  return onFlowPage ? (
    <Popover
      open={openSettings && !isReadOnly}
      onOpenChange={(open) => setOpenSettings(open && !isReadOnly)}
    >
      <PopoverAnchor asChild>
        <div
          className="relative flex min-w-0 items-center justify-center gap-2"
          data-testid="menu_bar_wrapper"
        >
          <div
            className="header-menu-bar hidden min-w-0 max-w-40 justify-end md:flex xl:max-w-full"
            data-testid="menu_flow_bar"
            id="menu_flow_bar_navigation"
          >
            {currentFolder?.name && (
              <div className="hidden min-w-0 max-w-full md:flex">
                <Button
                  unstyled
                  className={cn(
                    "flex min-w-0 max-w-full cursor-pointer items-center rounded-md px-1 py-0.5 text-sm text-muted-foreground hover:text-primary",
                    headerTriggerFocusClass,
                  )}
                  onClick={() => {
                    navigate(
                      currentFolder?.id
                        ? "/all/folder/" + currentFolder.id
                        : "/all",
                    );
                  }}
                >
                  <span className="truncate">
                    {getProjectDisplayName(currentFolder, t)}
                  </span>
                </Button>
              </div>
            )}
          </div>
          <div
            className="hidden w-fit shrink-0 select-none font-normal text-muted-foreground md:flex"
            data-testid="menu_bar_separator"
          >
            /
          </div>
          <div
            className={cn(
              `flex shrink-0 rounded p-1`,
              swatchColors[swatchIndex],
            )}
          >
            <IconComponent
              name={currentFlowIcon ?? "Workflow"}
              className="h-3.5 w-3.5"
            />
          </div>
          <PopoverTrigger asChild>
            <Button
              unstyled
              aria-label={flowDetailsLabel}
              className={cn(
                "group relative flex min-w-0 cursor-pointer items-center gap-2 rounded-md text-sm sm:whitespace-normal",
                headerTriggerFocusClass,
              )}
              data-testid="menu_bar_display"
              title={isReadOnly ? t("version.readOnly") : flowDetailsLabel}
              disabled={isReadOnly}
            >
              <span
                ref={measureRef}
                className="w-fit max-w-[35vw] truncate whitespace-pre text-mmd font-semibold sm:max-w-full sm:text-sm"
                aria-hidden="true"
                data-testid="flow_name"
              >
                {/* Empty while the flow loads: a placeholder name flashed on every flow switch. */}
                {currentFlowId === undefined
                  ? ""
                  : currentFlowName || t("flow.untitledFlow")}
              </span>
              <IconComponent
                name="pencil"
                ariaHidden
                className={cn(
                  "h-5 w-3.5 shrink-0 -translate-x-2 opacity-0 transition-all",
                  !openSettings &&
                    "sm:group-hover:translate-x-0 sm:group-hover:opacity-100 sm:group-focus-visible:translate-x-0 sm:group-focus-visible:opacity-100",
                )}
              />
            </Button>
          </PopoverTrigger>
          <div className={"ml-5 hidden shrink-0 items-center sm:flex"}>
            {!autoSaving && (
              <ShadTooltip
                content={
                  isReadOnly
                    ? t("version.readOnly")
                    : changesNotSaved
                      ? saveLoading
                        ? t("flow.saving")
                        : t("flow.saveChanges")
                      : t("flow.savedHover") +
                        (updatedAt
                          ? new Date(updatedAt).toLocaleString(uiLocale(), {
                              hour: "numeric",
                              minute: "numeric",
                            })
                          : t("flow.never"))
                }
                side="bottom"
                styleClasses="cursor-default z-10"
              >
                <div>
                  <Button
                    variant="primary"
                    size="iconMd"
                    disabled={
                      isReadOnly ||
                      !changesNotSaved ||
                      isBuilding ||
                      saveLoading
                    }
                    className={cn("h-7 w-7 border-border")}
                    onClick={handleSave}
                    aria-label={t("flow.saveFlow")}
                    data-testid="save-flow-button"
                  >
                    <IconComponent
                      name={saveLoading ? "Loader2" : "Save"}
                      className={cn("h-5 w-5", saveLoading && "animate-spin")}
                    />
                  </Button>
                </div>
              </ShadTooltip>
            )}
          </div>
        </div>
      </PopoverAnchor>
      <PopoverContent
        className="flex w-96 flex-col gap-4 p-4"
        align="center"
        sideOffset={15}
        aria-label={t("flow.flowSettings")}
      >
        <FlowSettingsComponent
          close={() => setOpenSettings(false)}
          open={openSettings}
        />
      </PopoverContent>
    </Popover>
  ) : (
    <></>
  );
});

export default MenuBar;
