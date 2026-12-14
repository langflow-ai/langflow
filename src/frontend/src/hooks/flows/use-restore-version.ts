import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";

/** One beat, then try again: long enough for the competing write to commit. */
const RETRY_BUSY_MS = 700;

export default function useRestoreVersion(
  flowId: string,
  versionToken?: string | null,
) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const clearPreview = useVersionPreviewStore((s) => s.clearPreview);
  const applyFlowToCanvas = useApplyFlowToCanvas();
  const [isRestoring, setIsRestoring] = useState(false);

  const restore = useCallback(
    async (
      versionId: string,
      options?: { saveDraft?: boolean; onSuccess?: () => void },
    ) => {
      const saveDraft = options?.saveDraft ?? true;
      const { draftGeneration } = useFlowStore.getState();
      setIsRestoring(true);
      try {
        // --- Phase 1: API call + canvas application ---
        // Errors here are shown to the user and abort the restore.
        const activate = () =>
          api.post(
            `${getURL("FLOWS")}/${flowId}/versions/${versionId}/activate`,
            null,
            {
              params: { save_draft: saveDraft },
              ...(versionToken
                ? { headers: { "If-Match": versionToken } }
                : {}),
            },
          );
        // A restore that lands at the same moment as an autosave finds the row
        // locked. Nothing is wrong with either write, so the second attempt is
        // the answer rather than telling the person the restore failed.
        let response: Awaited<ReturnType<typeof activate>>;
        try {
          response = await activate();
          // biome-ignore lint/suspicious/noExplicitAny: axios error shape
        } catch (busy: any) {
          if (busy?.response?.status !== 503) throw busy;
          await new Promise((resolve) => setTimeout(resolve, RETRY_BUSY_MS));
          response = await activate();
        }
        const updatedFlow = response.data;

        if (!updatedFlow.data) {
          throw new Error("Restored version contains no flow data");
        }

        queryClient.invalidateQueries({ queryKey: ["useGetFlowVersions"] });
        const current = useFlowStore.getState();
        if (current.currentFlow?.id !== flowId) {
          setIsRestoring(false);
          return;
        }
        if (current.draftGeneration === draftGeneration) {
          applyFlowToCanvas(updatedFlow);
          useFlowsManagerStore.getState().clearHistory(flowId);
        }
        // biome-ignore lint/suspicious/noExplicitAny: legacy
      } catch (err: any) {
        const apiDetail = err?.response?.data?.detail;
        const detailMessage =
          typeof apiDetail === "string" ? apiDetail : apiDetail?.message;
        const message =
          typeof detailMessage === "string"
            ? detailMessage
            : typeof err?.message === "string"
              ? err.message
              : t("errors.generic");
        setErrorData({
          title: t("errors.failedToRestoreVersion"),
          list: [message],
        });
        setIsRestoring(false);
        return;
      }

      // --- Phase 2: Post-restore cleanup ---
      // The restore succeeded. Errors here are logged but should not
      // undo the restore or show a misleading "failed to restore" toast.
      try {
        clearPreview();
        setSuccessData({ title: t("success.versionRestored") });
        options?.onSuccess?.();
      } catch (err) {
        console.error("useRestoreVersion: post-restore cleanup failed", err);
      } finally {
        setIsRestoring(false);
      }
    },
    [
      flowId,
      versionToken,
      queryClient,
      applyFlowToCanvas,
      clearPreview,
      setSuccessData,
      setErrorData,
      t,
    ],
  );

  return { restore, isRestoring };
}
