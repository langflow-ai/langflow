import { debounce } from "lodash";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { ChipTabs, ShellHeader } from "@/components/core/shellHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { usePermissions } from "@/contexts/permissionsContext";
import { useDeleteDeleteFlows } from "@/controllers/API/queries/flows/use-delete-delete-flows";
import { useGetDownloadFlows } from "@/controllers/API/queries/flows/use-get-download-flows";
import { ENABLE_MCP } from "@/customization/feature-flags";
import DeleteConfirmationModal from "@/modals/deleteConfirmationModal";
import useAlertStore from "@/stores/alertStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useUtilityStore } from "@/stores/utilityStore";
import { cn } from "@/utils/utils";

import type { FlowTabType } from "../../types";

interface HeaderComponentProps {
  flowType: FlowTabType;
  setFlowType: (flowType: FlowTabType) => void;
  view: "list" | "grid";
  setView: (view: "list" | "grid") => void;
  setNewProjectModal: (newProjectModal: boolean) => void;
  /**
   * Primary "New Flow" handler. Preferred when defined — bypasses the
   * templates modal and routes the user straight to a freshly-created
   * empty flow with the welcome overlay primed. Falls back to opening the
   * templates modal when not provided so legacy call sites still work.
   */
  onNewFlow?: () => void;
  folderName?: string;
  setSearch: (search: string) => void;
  isEmptyFolder: boolean;
  selectedFlows: string[];
}

const HeaderComponent = ({
  folderName = "",
  flowType,
  setFlowType,
  view,
  setView,
  setNewProjectModal,
  onNewFlow,
  setSearch,
  isEmptyFolder,
  selectedFlows,
}: HeaderComponentProps) => {
  const { t } = useTranslation();
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const isMCPEnabled = ENABLE_MCP;
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  // Debounce the setSearch function from the parent
  const debouncedSetSearch = useCallback(
    debounce((value: string) => {
      setSearch(value);
    }, 1000),
    [setSearch],
  );

  const { mutate: downloadFlows, isPending: isDownloading } =
    useGetDownloadFlows();
  const { mutate: deleteFlows, isPending: isDeleting } = useDeleteDeleteFlows();

  useEffect(() => {
    debouncedSetSearch(debouncedSearch);

    return () => {
      debouncedSetSearch.cancel(); // Cleanup on unmount
    };
  }, [debouncedSearch, debouncedSetSearch]);

  // If current flowType is not available based on feature flag, switch to flows
  useEffect(() => {
    if (
      (flowType === "mcp" && !isMCPEnabled) ||
      (flowType === "components" && isMCPEnabled)
    ) {
      setFlowType("flows");
    }
  }, [flowType, isMCPEnabled, setFlowType]);

  const handleSearch = (e: React.ChangeEvent<HTMLInputElement>) => {
    setDebouncedSearch(e.target.value);
  };

  const isDeploymentsEnabled = useUtilityStore(
    (s) => s.featureFlags.wxo_deployments === true,
  );
  const hideNewFlowButton = useUtilityStore((s) => s.hideNewFlowButton);

  // Determine which tabs to show based on feature flags
  const tabTypes = [
    "flows",
    ...(isMCPEnabled ? ["mcp"] : ["components"]),
    ...(isDeploymentsEnabled ? ["deployments"] : []),
  ];

  const handleDownload = () => {
    downloadFlows({ ids: selectedFlows });
    setSuccessData({ title: t("mainPage.flowsDownloadedSuccess") });
  };

  const flows = useFlowsManagerStore((state) => state.flows);
  const setFlows = useFlowsManagerStore((state) => state.setFlows);

  const handleDelete = () => {
    deleteFlows(
      { flow_ids: selectedFlows },
      {
        onSuccess: () => {
          setSuccessData({ title: t("mainPage.flowsDeletedSuccess") });
          if (flows) {
            setFlows(flows.filter((flow) => !selectedFlows.includes(flow.id)));
          }
        },
      },
    );
  };

  const hasSelection = selectedFlows.length > 0;

  // Bulk actions operate on the same flow ids as the per-card menu, so gate
  // them on the same actions: every selected flow must allow the action. This
  // keeps the single-item and bulk entry points consistent. Fail-open (no
  // provider / OSS pass-through) leaves both buttons enabled.
  const { can } = usePermissions();
  const canBulkDownload = selectedFlows.every((id) => can(id, "read"));
  const canBulkDelete = selectedFlows.every((id) => can(id, "delete"));

  const tabLabel = (type: string) =>
    type === "mcp"
      ? t("mainPage.mcpServer")
      : type === "flows"
        ? t("mainPage.tabFlows")
        : type === "deployments"
          ? t("mainPage.tabDeployments")
          : type === "components"
            ? t("mainPage.tabComponents")
            : type.charAt(0).toUpperCase() + type.slice(1);

  const showSearch = flowType !== "mcp" && flowType !== "deployments";

  // Tabs live in the top bar's left slot as chips; search, view and "New
  // flow" in its right slot. The page body keeps the title and bulk actions.
  const tabs = !isEmptyFolder && (
    <ChipTabs
      value={flowType}
      onChange={(type) => setFlowType(type as FlowTabType)}
      tabs={tabTypes.map((type) => ({
        value: type as FlowTabType,
        id: `${type}-btn`,
        testId: `${type}-btn`,
        label: (
          <>
            {tabLabel(type)}
            {type === "deployments" && (
              <Badge
                variant="purpleStatic"
                size="xq"
                className="h-auto shrink-0 rounded px-1 py-px text-[11px] leading-none text-accent-purple-foreground"
              >
                Beta
              </Badge>
            )}
          </>
        ),
      }))}
    />
  );

  const actions = !isEmptyFolder && (
    <>
      {showSearch && (
        <>
          <div className="w-56 lg:w-72">
            <Input
              icon="Search"
              data-testid="search-store-input"
              type="text"
              placeholder={t("mainPage.searchPlaceholder", {
                flowType: t(`mainPage.flowType.${flowType}`),
              })}
              className="!h-8 !rounded-full !border-border/60 !text-mmd"
              inputClassName="!text-mmd"
              value={debouncedSearch}
              onChange={handleSearch}
            />
          </div>
          <div className="flex h-8 items-center rounded-full bg-muted p-0.5">
            {["list", "grid"].map((viewType) => (
              <Button
                key={viewType}
                unstyled
                size="icon"
                className={cn(
                  "flex h-7 w-7 items-center justify-center rounded-full transition-colors",
                  view === viewType
                    ? "bg-background text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => setView(viewType as "list" | "grid")}
                aria-label={t(
                  viewType === "list" ? "flows.viewList" : "flows.viewGrid",
                )}
                aria-pressed={view === viewType}
              >
                <ForwardedIconComponent
                  name={viewType === "list" ? "Menu" : "LayoutGrid"}
                  aria-hidden="true"
                  className="h-3.5 w-3.5"
                />
              </Button>
            ))}
          </div>
        </>
      )}
      {!hideNewFlowButton && (
        <Button
          variant="default"
          className="h-8 gap-1.5 rounded-full px-3.5 !text-mmd font-medium"
          onClick={() => (onNewFlow ? onNewFlow() : setNewProjectModal(true))}
          id="new-project-btn"
          data-testid="new-project-btn"
        >
          <ForwardedIconComponent
            name="Plus"
            aria-hidden="true"
            className="h-4 w-4"
          />
          <span className="whitespace-nowrap">{t("mainPage.newFlow")}</span>
        </Button>
      )}
    </>
  );

  return (
    <>
      <ShellHeader left={tabs} right={actions} fallbackClassName="pb-4" />
      <div
        className={cn(
          "flex items-center justify-end gap-3",
          hasSelection && "pb-4",
        )}
        data-testid="mainpage_title"
      >
        {/* The open project is named by the sidebar; keep a heading for screen readers. */}
        <h1 className="sr-only">{folderName}</h1>
        <div
          className={cn(
            "flex w-0 shrink-0 items-center justify-end gap-2 overflow-hidden opacity-0 transition-all duration-300",
            hasSelection && "w-36 opacity-100",
          )}
        >
          <Button
            variant="outline"
            size="iconMd"
            className="h-8 w-8"
            data-testid="download-bulk-btn"
            onClick={handleDownload}
            loading={isDownloading}
            disabled={!canBulkDownload}
            tabIndex={hasSelection && canBulkDownload ? 0 : -1}
            aria-label={t("flows.downloadSelected")}
          >
            <ForwardedIconComponent name="Download" />
          </Button>
          <DeleteConfirmationModal
            asChild
            onConfirm={handleDelete}
            description={"flow" + (selectedFlows.length > 1 ? "s" : "")}
            note={
              "and " +
              (selectedFlows.length > 1 ? "their" : "its") +
              " message history"
            }
          >
            <Button
              variant="destructive"
              size="iconMd"
              className="px-2.5 !text-mmd"
              data-testid="delete-bulk-btn"
              loading={isDeleting}
              disabled={!canBulkDelete}
              tabIndex={hasSelection && canBulkDelete ? 0 : -1}
            >
              <ForwardedIconComponent name="Trash2" />
              {t("mainPage.delete")}
            </Button>
          </DeleteConfirmationModal>
        </div>
      </div>
    </>
  );
};

export default HeaderComponent;
