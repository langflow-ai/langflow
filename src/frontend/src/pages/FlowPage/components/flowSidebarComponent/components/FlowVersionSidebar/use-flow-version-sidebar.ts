import { cloneDeep } from "lodash";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import {
  useDeleteVersionEntry,
  useGetFlowVersionEntry,
  useGetFlowVersions,
} from "@/controllers/API/queries/flow-version";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowVersionEntry } from "@/types/flow/version";
import {
  downloadFlow,
  processFlows,
  removeApiKeys,
} from "@/utils/reactflowUtils";
import { CURRENT_DRAFT_ID } from "./constants";

export function useFlowVersionSidebar(
  flowId: string,
  requestedVersionId?: string,
  onVersionLinkConsumed?: () => void,
) {
  const { t } = useTranslation();
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const setPreview = useVersionPreviewStore((s) => s.setPreview);
  const clearPreview = useVersionPreviewStore((s) => s.clearPreview);
  const setPreviewLoading = useVersionPreviewStore((s) => s.setPreviewLoading);
  const storePreviewId = useVersionPreviewStore((s) => s.previewId);

  const [selectedId, setSelectedId] = useState<string>(CURRENT_DRAFT_ID);

  useEffect(() => {
    setSelectedId(storePreviewId ?? CURRENT_DRAFT_ID);
  }, [storePreviewId]);

  const currentFlow = useFlowStore((s) => s.currentFlow);

  useEffect(() => {
    if (!requestedVersionId || currentFlow?.id !== flowId) return;
    setSelectedId(requestedVersionId);
    onVersionLinkConsumed?.();
  }, [requestedVersionId, currentFlow?.id, flowId, onVersionLinkConsumed]);

  const { mutate: deleteEntry, isPending: isDeleting } =
    useDeleteVersionEntry();

  const [animatingId, setAnimatingId] = useState<string | null>(null);
  const prevVersionCountRef = useRef<number>(0);

  const [deleteDialogEntry, setDeleteDialogEntry] =
    useState<FlowVersionEntry | null>(null);

  const [originalDraft] = useState(() => {
    const { nodes, edges, currentFlow } = useFlowStore.getState();
    return {
      version: currentFlow?.version_token,
      graph: cloneDeep({ nodes: nodes ?? [], edges: edges ?? [] }),
    };
  });
  const getDraft = useCallback(() => {
    const draft = useFlowStore.getState().currentFlow;
    if (
      draft?.id === flowId &&
      draft.data &&
      draft.version_token !== originalDraft.version
    ) {
      return cloneDeep({ nodes: draft.data.nodes, edges: draft.data.edges });
    }
    return cloneDeep(originalDraft.graph);
  }, [flowId, originalDraft]);

  const {
    data: versionResponse,
    isLoading,
    isError: isListError,
  } = useGetFlowVersions({ flowId, all: true }, { refetchInterval: 10000 });

  const versions = versionResponse?.entries;
  const maxEntries = versionResponse?.max_entries;

  useEffect(() => {
    const newLen = versions?.length ?? 0;
    if (newLen > prevVersionCountRef.current && versions?.[0]) {
      setAnimatingId(versions[0].id);
      const t = setTimeout(() => setAnimatingId(null), 500);
      prevVersionCountRef.current = newLen;
      return () => clearTimeout(t);
    }
    prevVersionCountRef.current = newLen;
  }, [versions]);

  const selectedVersionId = selectedId !== CURRENT_DRAFT_ID ? selectedId : "";
  const {
    data: selectedEntryFull,
    isLoading: isLoadingEntry,
    isError: isEntryError,
  } = useGetFlowVersionEntry(
    { flowId, versionId: selectedVersionId },
    { enabled: !!selectedVersionId, gcTime: 0, staleTime: 0 },
  );

  useEffect(() => {
    setPreviewLoading(isLoadingEntry);
  }, [isLoadingEntry, setPreviewLoading]);

  const processedPreview = useMemo<{
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    nodes: any[];
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    edges: any[];
    error?: boolean;
    errorMessage?: string;
  } | null>(() => {
    if (selectedId === CURRENT_DRAFT_ID || !selectedEntryFull?.data)
      return null;

    try {
      const clonedData = cloneDeep(selectedEntryFull.data);
      // biome-ignore lint/suspicious/noExplicitAny: legacy
      const flow = { data: clonedData, is_component: false } as any;
      processFlows([flow]);
      return { nodes: flow.data.nodes, edges: flow.data.edges };
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : String(err);
      console.error("Failed to process version flow data for preview:", err);
      return { nodes: [], edges: [], error: true, errorMessage };
    }
  }, [selectedId, selectedEntryFull?.data]);

  // Whether the canvas was ever swapped away from the draft. Restoring is only
  // meaningful after that: writing the draft back over itself replaces every
  // node with a clone of equal content but new identity, and the autosave that
  // follows records the person as having edited a flow they only looked at —
  // which is enough to turn the next version check into a conflict dialog about
  // changes they never made.
  const previewedSomething = useRef(false);

  useLayoutEffect(() => {
    if (processedPreview && !processedPreview.error) {
      previewedSomething.current = true;
      useFlowStore.setState({
        nodes: processedPreview.nodes,
        edges: processedPreview.edges,
      });
    } else if (
      previewedSomething.current &&
      (selectedId === CURRENT_DRAFT_ID || processedPreview?.error)
    ) {
      useFlowStore.setState(getDraft());
    }
    // Fit the canvas to the new nodes after ReactFlow processes the state update.
    requestAnimationFrame(() => {
      useFlowStore.getState().reactFlowInstance?.fitView();
    });
  }, [processedPreview, selectedId, getDraft]);

  useEffect(() => {
    if (processedPreview?.error) {
      setErrorData({
        title: t("flowVersion.dataCannotBeRendered"),
        ...(processedPreview.errorMessage
          ? { list: [processedPreview.errorMessage] }
          : {}),
      });
    }
  }, [processedPreview?.error, processedPreview?.errorMessage, setErrorData]);

  useEffect(() => {
    if (
      processedPreview &&
      !processedPreview.error &&
      selectedId !== CURRENT_DRAFT_ID
    ) {
      const tag = selectedEntryFull?.version_tag ?? "";
      setPreview(
        processedPreview.nodes,
        processedPreview.edges,
        tag,
        selectedId,
        selectedEntryFull?.description ?? null,
      );
    } else if (selectedId === CURRENT_DRAFT_ID || processedPreview?.error) {
      const { nodes, edges } = getDraft();
      setPreview(nodes, edges, "Current Draft", null);
    }
  }, [
    processedPreview,
    selectedId,
    selectedEntryFull?.version_tag,
    selectedEntryFull?.description,
    setPreview,
    getDraft,
  ]);

  // biome-ignore lint/suspicious/noExplicitAny: legacy
  const autoSaveFnRef = useRef<any>(null);
  const registeredAutoSave = useFlowStore((s) => s.autoSaveFlow);
  const inspectionPanelWasVisible = useRef(false);
  useLayoutEffect(() => {
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    const currentAutoSave = useFlowStore.getState().autoSaveFlow as any;
    if (currentAutoSave) {
      if (typeof currentAutoSave.flush === "function") {
        currentAutoSave.flush();
      }
      autoSaveFnRef.current = currentAutoSave;
      useFlowStore.setState({ autoSaveFlow: undefined });
    }

    inspectionPanelWasVisible.current =
      useFlowStore.getState().inspectionPanelVisible;
    if (inspectionPanelWasVisible.current) {
      useFlowStore.setState({ inspectionPanelVisible: false });
    }

    return () => {
      // Each cleanup step is isolated so a failure in one does not skip
      // the rest. Auto-save restoration is especially critical — if it is
      // skipped the user silently loses all future saves until page refresh.

      try {
        const wasRestored = useVersionPreviewStore.getState().didRestore;
        // Same reason as the effect above: with nothing previewed there is
        // nothing to put back, and putting it back anyway looks like an edit.
        if (
          !wasRestored &&
          previewedSomething.current &&
          useFlowStore.getState().currentFlow?.id === flowId
        ) {
          useFlowStore.setState(getDraft());
        }
      } catch (err) {
        console.error("Version sidebar cleanup: failed to restore draft", err);
      }

      try {
        clearPreview();
      } catch (err) {
        console.error("Version sidebar cleanup: failed to clear preview", err);
      }

      try {
        useVersionPreviewStore.setState({ didRestore: false });
      } catch (err) {
        console.error(
          "Version sidebar cleanup: failed to reset didRestore",
          err,
        );
      }

      try {
        if (
          autoSaveFnRef.current &&
          useFlowStore.getState().currentFlow?.id === flowId &&
          !useFlowStore.getState().autoSaveFlow
        ) {
          useFlowStore.setState({ autoSaveFlow: autoSaveFnRef.current });
        }
        autoSaveFnRef.current = null;
      } catch (err) {
        console.error(
          "Version sidebar cleanup: CRITICAL — failed to restore autoSaveFlow",
          err,
        );
      }

      try {
        if (inspectionPanelWasVisible.current) {
          useFlowStore.setState({ inspectionPanelVisible: true });
          inspectionPanelWasVisible.current = false;
        }
      } catch (err) {
        console.error(
          "Version sidebar cleanup: failed to restore inspection panel",
          err,
        );
      }
    };
  }, [clearPreview, flowId, getDraft]);

  useLayoutEffect(() => {
    // The canvas can register its autosave after the sidebar's first layout.
    // Keep it paused for the entire preview, including a direct version link.
    if (
      !registeredAutoSave ||
      useFlowStore.getState().autoSaveFlow !== registeredAutoSave
    )
      return;
    registeredAutoSave.flush?.();
    autoSaveFnRef.current = registeredAutoSave;
    useFlowStore.setState({ autoSaveFlow: undefined });
  }, [registeredAutoSave]);

  const handleSelectEntry = useCallback((entryId: string) => {
    setSelectedId(entryId);
  }, []);

  const handleExport = useCallback(
    async (entry: FlowVersionEntry) => {
      try {
        const response = await api.get(
          `${getURL("FLOWS")}/${flowId}/versions/${entry.id}`,
        );
        const data = response.data?.data;
        const tag = response.data?.version_tag ?? "version";
        if (!data) {
          setErrorData({ title: t("errors.noDataToExport") });
          return;
        }
        const flowName = `${currentFlow?.name || "flow"}_${tag}`;
        const flowToExport = removeApiKeys({
          id: currentFlow?.id ?? "",
          data,
          name: flowName,
          description: currentFlow?.description ?? "",
          is_component: false,
          // biome-ignore lint/suspicious/noExplicitAny: legacy
        } as any);
        downloadFlow(flowToExport, flowName, currentFlow?.description ?? "");
        // biome-ignore lint/suspicious/noExplicitAny: legacy
      } catch (err: any) {
        const detail = err?.response?.data?.detail;
        const message = detail ?? err?.message ?? "Unknown error";
        setErrorData({
          title: t("errors.failedToExportVersion"),
          list: [message],
        });
      }
    },
    [flowId, currentFlow, setErrorData],
  );

  const handleDelete = useCallback(
    (entry: FlowVersionEntry) => {
      setDeleteDialogEntry(null);
      const entries = versions ?? [];
      const currentIndex = entries.findIndex((e) => e.id === entry.id);
      const nextEntry =
        currentIndex > 0
          ? entries[currentIndex - 1]
          : entries[currentIndex + 1];
      deleteEntry(
        { flowId, versionId: entry.id },
        {
          onSuccess: () => {
            setSuccessData({ title: t("success.versionDeleted") });
            // Select the next entry (triggers fetch + preview via existing
            // effects) instead of setting empty arrays into the store which
            // would cause a blank canvas flash.
            setSelectedId(nextEntry?.id ?? CURRENT_DRAFT_ID);
          },
          // biome-ignore lint/suspicious/noExplicitAny: legacy
          onError: (err: any) => {
            const detail = err?.response?.data?.detail;
            setErrorData({
              title: t("errors.failedToDeleteVersion"),
              ...(detail ? { list: [detail] } : {}),
            });
          },
        },
      );
    },
    [flowId, versions, deleteEntry, setSuccessData, setErrorData],
  );

  const isViewingDraft = selectedId === CURRENT_DRAFT_ID;

  return {
    selectedId,
    animatingId,
    deleteDialogEntry,
    setDeleteDialogEntry,
    versions,
    maxEntries,
    isLoading,
    isListError,
    isEntryError,
    processedPreview,
    isDeleting,
    isViewingDraft,
    handleSelectEntry,
    handleExport,
    handleDelete,
  };
}
