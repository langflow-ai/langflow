import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useParams } from "react-router-dom";
import PaginatorComponent from "@/components/common/paginatorComponent";
import CardsWrapComponent from "@/components/core/cardsWrapComponent";
import { useStartNewFlow } from "@/components/core/flowBuilderWelcome/hooks/use-start-new-flow";
import { IS_MAC } from "@/constants/constants";
import { PermissionsProvider } from "@/contexts/permissionsContext";
import { useGetFolderQuery } from "@/controllers/API/queries/folders/use-get-folder";
import { useGetProjectTypesQuery } from "@/controllers/API/queries/folders/use-get-project-types";
import { CustomBanner } from "@/customization/components/custom-banner";
import { CustomMcpServerTab } from "@/customization/components/custom-McpServerTab";
import CustomProjectHome from "@/customization/components/custom-project-home";
import {
  ENABLE_DATASTAX_LANGFLOW,
  ENABLE_MCP,
} from "@/customization/feature-flags";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useDocumentTitle } from "@/hooks/use-document-title";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useFolderStore } from "@/stores/foldersStore";
import { getProjectDisplayName } from "@/utils/project-display-name";
import HeaderComponent from "../../components/header";
import ListComponent from "../../components/list";
import ListSkeleton from "../../components/listSkeleton";
import ModalsComponent from "../../components/modalsComponent";
import useFileDrop from "../../hooks/use-on-file-drop";
import type { FlowTabType } from "../../types";
import DeploymentsPage from "../deploymentsPage/deployments-page";
import EmptyFolder from "../emptyFolder";

// Loaded on demand: the project form renders through the canvas field widgets, which is a far
// bigger tree than the rest of this page needs.
const HarnessPage = lazy(() => import("../harnessPage/harness-page"));

import { isFolderEmpty } from "./utils/isFolderEmpty";

// Keyed by the active tab, not the route: Flows and Deployments share /flows
// and only differ by which header tab is selected.
const PAGE_TITLE_KEYS: Record<FlowTabType, string> = {
  flows: "mainPage.tabFlows",
  deployments: "mainPage.tabDeployments",
  components: "mainPage.tabComponents",
  mcp: "mainPage.mcpServer",
  harness: "mainPage.tabHarness",
};

const HomePage = ({ type }: { type: "flows" | "components" | "mcp" }) => {
  const { t } = useTranslation();
  const [view, setView] = useState<"grid" | "list">(() => {
    const savedView = localStorage.getItem("view");
    return savedView === "grid" || savedView === "list" ? savedView : "list";
  });
  const [newProjectModal, setNewProjectModal] = useState(false);
  const { folderId } = useParams();
  const location = useLocation();
  const [pageIndex, setPageIndex] = useState(1);
  const [pageSize, setPageSize] = useState(12);
  const [search, setSearch] = useState("");
  const [isEmptyFolder, setIsEmptyFolder] = useState<boolean | null>(null);
  const navigate = useCustomNavigate();

  const [flowType, setFlowType] = useState<FlowTabType>(
    new URLSearchParams(location.search).get("tab") === "harness"
      ? "harness"
      : (location.state as Record<string, unknown>)?.flowType === "deployments"
        ? "deployments"
        : type,
  );
  useDocumentTitle(t(PAGE_TITLE_KEYS[flowType]));
  const myCollectionId = useFolderStore((state) => state.myCollectionId);
  const folders = useFolderStore((state) => state.folders);
  const currentFolderId = folderId ?? myCollectionId;
  const currentFolder =
    folders.find((folder) => folder.id === currentFolderId) ?? folders[0];
  const folderName = currentFolder?.name ?? "";
  const folderDisplayName = currentFolder
    ? getProjectDisplayName(currentFolder, t)
    : "";
  // Cached for the session, so this costs nothing beyond the first project page.
  const { data: projectTypes } = useGetProjectTypesQuery();
  const flows = useFlowsManagerStore((state) => state.flows);
  // The primary "New Flow" handler — creates an empty flow, primes the
  // welcome overlay store, and navigates to the canvas. Replaces the old
  // "open the templates modal" behavior. The templates modal is still
  // reachable from inside the welcome via "Browse more templates".
  const startNewFlow = useStartNewFlow();

  useEffect(() => {
    // Only check if we have a folderId and folders have loaded
    if (folderId && folders && folders.length > 0) {
      const folderExists = folders.find((folder) => folder.id === folderId);
      if (!folderExists) {
        // Folder doesn't exist for this user, redirect to /all
        console.error("Invalid folderId, redirecting to /all");
        navigate("/all");
      }
    }
  }, [folderId, folders, navigate]);

  // The page loads from `folderId ?? myCollectionId` (the default-collection
  // route omits the id), so permission checks must scope to the same project.
  const permissionsFolderId = folderId ?? myCollectionId;

  // Each project opens at its first page. The reset runs during render, not in
  // an effect, and the render that notices the switch already asks for page 1,
  // so the old project's page number is never requested for the new project.
  const [pagedFolderId, setPagedFolderId] = useState(currentFolderId);
  const projectChanged = pagedFolderId !== currentFolderId;
  if (projectChanged) {
    setPagedFolderId(currentFolderId);
    setPageIndex(1);
    // Opening another project reuses this page, so a link that asks for the harness tab must
    // select it on arrival, not only on the first mount.
    if (new URLSearchParams(location.search).get("tab") === "harness")
      setFlowType("harness");
  }

  const { data: folderData, isLoading } = useGetFolderQuery({
    id: folderId ?? myCollectionId,
    page: projectChanged ? 1 : pageIndex,
    size: pageSize,
    is_component: flowType === "components",
    is_flow: flowType === "flows",
    search,
  });

  const data = {
    flows: folderData?.flows?.items ?? [],
    name: folderData?.folder?.name ?? "",
    description: folderData?.folder?.description ?? "",
    parent_id: folderData?.folder?.parent_id ?? "",
    components: folderData?.folder?.components ?? [],
    project_type:
      folderData?.folder?.project_type ?? currentFolder?.project_type,
    project_config: folderData?.folder?.project_config ?? null,
    pagination: {
      page: folderData?.flows?.page ?? 1,
      size: folderData?.flows?.size ?? 12,
      total: folderData?.flows?.total ?? 0,
      pages: folderData?.flows?.pages ?? 0,
    },
  };

  // The open project's type, so the tab can name it rather than use a fixed word.
  const openProjectType = projectTypes?.find(
    (candidate) => candidate.name === data.project_type,
  );

  // Flow ids to evaluate for the permission gate. Only the flows/components
  // tabs render selectable, gated cards; other tabs send no ids so the query
  // is disabled and the gate fails open. Shared by the header bulk actions and
  // the per-card menus so both entry points agree on what is allowed.
  const permissionGatedFlowIds =
    flowType === "flows" || flowType === "components"
      ? data.flows.map((flow) => flow.id)
      : [];

  useEffect(() => {
    localStorage.setItem("view", view);
  }, [view]);

  const handlePageChange = useCallback((newPageIndex, newPageSize) => {
    setPageIndex(newPageIndex);
    setPageSize(newPageSize);
  }, []);

  const onSearch = useCallback((newSearch) => {
    setSearch(newSearch);
    setPageIndex(1);
  }, []);

  useEffect(() => {
    // Wait until both the global flows store has populated and the folder
    // query has settled (success or error) before deciding whether the
    // folder is empty. This avoids a one-frame flash of <EmptyFolder> on
    // initial mount and right after login, when the store is briefly
    // stale. Gating on isLoading instead of folderData lets us still
    // resolve when the query settles with no folder to read (it returns
    // null when there is no valid folder id, after deleting all folders).
    if (flows === undefined || isLoading) return;
    setIsEmptyFolder(
      isFolderEmpty({
        flows,
        folderId: folderId ?? myCollectionId ?? "",
        folderTotal: folderData?.flows?.total,
        enableMcp: ENABLE_MCP,
      }),
    );
  }, [flows, folderId, myCollectionId, folderData, isLoading]);

  const handleFileDrop = useFileDrop(isEmptyFolder ? undefined : flowType);

  useEffect(() => {
    if (
      !isEmptyFolder &&
      flows?.find(
        (flow) =>
          flow.folder_id === (folderId ?? myCollectionId) &&
          flow.is_component === (flowType === "components"),
      ) === undefined
    ) {
      const otherTabHasItems =
        flows?.find(
          (flow) =>
            flow.folder_id === (folderId ?? myCollectionId) &&
            flow.is_component === (flowType === "flows"),
        ) !== undefined;

      if (otherTabHasItems) {
        setFlowType(flowType === "flows" ? "components" : "flows");
      }
    }
  }, [isEmptyFolder]);

  const [selectedFlows, setSelectedFlows] = useState<string[]>([]);
  const [lastSelectedIndex, setLastSelectedIndex] = useState<number | null>(
    null,
  );
  const [isShiftPressed, setIsShiftPressed] = useState(false);
  const [isCtrlPressed, setIsCtrlPressed] = useState(false);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Only track these keys when we're in list/selection mode and not when a modal is open
      // or when an input field is focused
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement ||
        (e.target instanceof HTMLElement && e.target.isContentEditable)
      ) {
        return;
      }

      if (e.key === "Shift") {
        setIsShiftPressed(true);
      } else if ((!IS_MAC && e.key === "Control") || e.key === "Meta") {
        setIsCtrlPressed(true);
      }
    };

    const handleKeyUp = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement ||
        (e.target instanceof HTMLElement && e.target.isContentEditable)
      ) {
        return;
      }

      if (e.key === "Shift") {
        setIsShiftPressed(false);
      } else if ((!IS_MAC && e.key === "Control") || e.key === "Meta") {
        setIsCtrlPressed(false);
      }
    };

    // Reset key states when window loses focus
    const handleBlur = () => {
      setIsShiftPressed(false);
      setIsCtrlPressed(false);
    };

    // Only add listeners if we're in flows or components mode, not MCP mode
    if (flowType === "flows" || flowType === "components") {
      document.addEventListener("keydown", handleKeyDown);
      document.addEventListener("keyup", handleKeyUp);
      window.addEventListener("blur", handleBlur);
    }

    // Clean up event listeners when component unmounts
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("keyup", handleKeyUp);
      window.removeEventListener("blur", handleBlur);

      // Reset key states on unmount
      setIsShiftPressed(false);
      setIsCtrlPressed(false);
    };
  }, [flowType]);

  const setSelectedFlow = useCallback(
    (selected: boolean, flowId: string, index: number) => {
      setLastSelectedIndex(index);
      if (isShiftPressed && lastSelectedIndex !== null) {
        // Find the indices of the last selected and current flow
        const flows = data.flows;

        // Determine the range to select
        const start = Math.min(lastSelectedIndex, index);
        const end = Math.max(lastSelectedIndex, index);
        // Get all flow IDs in the range
        const flowsToSelect = flows
          .slice(start, end + 1)
          .map((flow) => flow.id);

        // Update selection
        if (selected) {
          setSelectedFlows((prev) =>
            Array.from(new Set([...prev, ...flowsToSelect])),
          );
        } else {
          setSelectedFlows((prev) =>
            prev.filter((id) => !flowsToSelect.includes(id)),
          );
        }
      } else {
        if (selected) {
          setSelectedFlows([...selectedFlows, flowId]);
        } else {
          setSelectedFlows(selectedFlows.filter((id) => id !== flowId));
        }
      }
    },
    [selectedFlows, lastSelectedIndex, data.flows, isShiftPressed],
  );

  useEffect(() => {
    setSelectedFlows((old) =>
      old.filter((id) => data.flows.some((flow) => flow.id === id)),
    );
  }, [folderData?.flows?.items]);

  // Reset key states when navigating away
  useEffect(() => {
    return () => {
      setIsShiftPressed(false);
      setIsCtrlPressed(false);
    };
  }, [folderId]);

  return (
    <CardsWrapComponent
      onFileDrop={flowType === "mcp" ? undefined : handleFileDrop}
      dragMessage={
        isEmptyFolder
          ? t("home.dragFlowsOrComponents")
          : t("home.dragFlowType", { flowType })
      }
    >
      <CustomProjectHome
        description={data.description}
        flowType={flowType}
        flows={data.flows}
        folderDisplayName={folderDisplayName}
        folderName={folderName}
        isLoading={isLoading}
        onNewFlow={startNewFlow}
        onSearch={onSearch}
        setFlowType={setFlowType}
      >
        <div
          className="flex h-full w-full flex-col overflow-y-auto"
          data-testid="cards-wrapper"
        >
          <div className="flex h-full w-full flex-col 3xl:container">
            {ENABLE_DATASTAX_LANGFLOW && <CustomBanner />}
            <div className="flex flex-1 flex-col justify-start p-4">
              <PermissionsProvider
                resourceType="flow"
                resourceIds={permissionGatedFlowIds}
                domain={
                  permissionsFolderId
                    ? `project:${permissionsFolderId}`
                    : undefined
                }
              >
                <div className="flex h-full flex-col justify-start">
                  <HeaderComponent
                    folderName={folderDisplayName}
                    flowType={flowType}
                    setFlowType={setFlowType}
                    view={view}
                    setView={setView}
                    setNewProjectModal={setNewProjectModal}
                    onNewFlow={startNewFlow}
                    setSearch={onSearch}
                    isEmptyFolder={isEmptyFolder === true}
                    selectedFlows={selectedFlows}
                    hasProjectForm={
                      projectTypes
                        ? Boolean(
                            openProjectType &&
                              (Object.keys(openProjectType.template).length ||
                                openProjectType.panels?.length),
                          )
                        : undefined
                    }
                    projectTypeLabel={openProjectType?.display_name}
                  />
                  {isEmptyFolder === true ? (
                    // A typed project is configurable before it holds any flow, so its form wins
                    // over the "this project is empty" prompt while its tab is selected.
                    flowType === "harness" && currentFolderId ? (
                      <Suspense fallback={null}>
                        <HarnessPage
                          key={currentFolderId}
                          projectId={currentFolderId}
                          projectType={data.project_type ?? "flows"}
                          projectConfig={data.project_config}
                        />
                      </Suspense>
                    ) : (
                      <EmptyFolder
                        setOpenModal={setNewProjectModal}
                        onNewFlow={startNewFlow}
                      />
                    )
                  ) : (
                    <div className="flex h-full flex-col">
                      {isLoading || isEmptyFolder === null ? (
                        view === "grid" ? (
                          <div className="mt-4 grid grid-cols-1 gap-1 md:grid-cols-2 lg:grid-cols-3">
                            <ListSkeleton />
                            <ListSkeleton />
                          </div>
                        ) : (
                          <div className="mt-4 flex flex-col gap-1">
                            <ListSkeleton />
                            <ListSkeleton />
                          </div>
                        )
                      ) : flowType === "mcp" ? (
                        <CustomMcpServerTab folderName={folderName} />
                      ) : flowType === "deployments" ? (
                        <DeploymentsPage />
                      ) : flowType === "harness" && currentFolderId ? (
                        <Suspense fallback={null}>
                          <HarnessPage
                            // Remounts per project: unsaved edits must not follow the user
                            // into a different project's form.
                            key={currentFolderId}
                            projectId={currentFolderId}
                            projectType={data.project_type ?? "flows"}
                            projectConfig={data.project_config}
                          />
                        </Suspense>
                      ) : (flowType === "flows" || flowType === "components") &&
                        data &&
                        data.pagination.total > 0 ? (
                        view === "grid" ? (
                          <div className="mt-4 grid grid-cols-1 gap-1 md:grid-cols-2 lg:grid-cols-3">
                            {data.flows.map((flow, index) => (
                              <ListComponent
                                key={flow.id}
                                flowData={flow}
                                selected={selectedFlows.includes(flow.id)}
                                setSelected={(selected) =>
                                  setSelectedFlow(selected, flow.id, index)
                                }
                                shiftPressed={isShiftPressed || isCtrlPressed}
                              />
                            ))}
                          </div>
                        ) : (
                          <div className="mt-4 flex flex-col gap-1">
                            {data.flows.map((flow, index) => (
                              <ListComponent
                                key={flow.id}
                                flowData={flow}
                                selected={selectedFlows.includes(flow.id)}
                                setSelected={(selected) =>
                                  setSelectedFlow(selected, flow.id, index)
                                }
                                shiftPressed={isShiftPressed || isCtrlPressed}
                              />
                            ))}
                          </div>
                        )
                      ) : (
                        <div className="pt-24 text-center text-sm text-secondary-foreground">
                          {t("home.flowTypeNotSupported", { flowType })}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </PermissionsProvider>
            </div>
            {(flowType === "flows" || flowType === "components") &&
              !isLoading &&
              !isEmptyFolder &&
              data.pagination.total >= 10 && (
                <div className="flex justify-end px-3 py-4">
                  <PaginatorComponent
                    pageIndex={data.pagination.page}
                    pageSize={data.pagination.size}
                    rowsCount={[12, 24, 48, 96]}
                    totalRowsCount={data.pagination.total}
                    paginate={handlePageChange}
                    pages={data.pagination.pages}
                    isComponent={flowType === "components"}
                  />
                </div>
              )}
          </div>
        </div>
      </CustomProjectHome>

      <ModalsComponent
        openModal={newProjectModal}
        setOpenModal={setNewProjectModal}
        openDeleteFolderModal={false}
        setOpenDeleteFolderModal={() => {}}
        handleDeleteFolder={() => {}}
      />
    </CardsWrapComponent>
  );
};

export default HomePage;
