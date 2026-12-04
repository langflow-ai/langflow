import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import {
  askToRestoreWithFixes,
  type GraphViolation,
  previewFixesFor,
  refusedViolations,
} from "@/hooks/flows/refused-restore";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import useRegisterConflict, {
  reviewedVersionHeaders,
} from "@/hooks/flows/use-register-conflict";
import { versionConflictDetail } from "@/hooks/flows/version-conflict";
import useAlertStore from "@/stores/alertStore";
import { liveSession } from "@/stores/multiplayerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowOperation } from "@/utils/flow-operations/apply";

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
  const registerConflict = useRegisterConflict();
  const [isRestoring, setIsRestoring] = useState(false);

  const restore = useCallback(
    async (
      versionId: string,
      options?: { saveDraft?: boolean; onSuccess?: () => void },
    ) => {
      const saveDraft = options?.saveDraft ?? true;
      setIsRestoring(true);
      // In a multiplayer session the activation is checked against the flow
      // this session has caught up to, after its own edits are on the server.
      const session = liveSession(flowId);
      let ifMatch = versionToken
        ? { "If-Match": versionToken }
        : reviewedVersionHeaders(flowId);
      if (session) {
        const token = await session.versionToken();
        if (!token) {
          setErrorData({ title: t("multiplayer.restoreBusy") });
          setIsRestoring(false);
          return;
        }
        ifMatch = { "If-Match": token };
      }
      // Set inside `attempt`, so it is typed here, not narrowed to null.
      let fixed = null as GraphViolation[] | null;
      try {
        // --- Phase 1: API call + canvas application ---
        // Errors here are shown to the user and abort the restore.
        const activate = (fixes?: FlowOperation[], repair = false) =>
          api.post(
            `${getURL("FLOWS")}/${flowId}/versions/${versionId}/activate`,
            fixes ? { fixes } : null,
            {
              params: {
                save_draft: saveDraft,
                ...(repair && { repair_invalid_graph: true }),
              },
              // The token the caller holds for the persisted flow, else the one
              // the editor built on.
              headers: ifMatch,
            },
          );
        // A restore that lands at the same moment as an autosave finds the row
        // locked. Nothing is wrong with either write, so the second attempt is
        // the answer rather than telling the person the restore failed.
        const send = async (fixes?: FlowOperation[], repair = false) => {
          try {
            return await activate(fixes, repair);
            // biome-ignore lint/suspicious/noExplicitAny: axios error shape
          } catch (busy: any) {
            if (busy?.response?.status !== 503) throw busy;
            await new Promise((resolve) => setTimeout(resolve, RETRY_BUSY_MS));
            return activate(fixes, repair);
          }
        };
        // The first refusal decides the one resend: the preview's fixes for the
        // edges only the client can fix, and, when the user agrees, the server's
        // fixes for the rest.
        const attempt = async (): Promise<Awaited<
          ReturnType<typeof activate>
        > | null> => {
          try {
            return await send();
          } catch (err) {
            const refused = refusedViolations(err);
            if (!refused) throw err;
            let fixes: FlowOperation[] | undefined;
            if (refused.manual.length > 0) {
              fixes = previewFixesFor(refused.manual);
              if (fixes.length === 0) throw err;
              fixed = refused.manual;
            }
            if (refused.auto.length === 0) return send(fixes);
            return askToRestoreWithFixes(refused.auto, () => send(fixes, true));
          }
        };
        const response = await attempt();
        if (!response) {
          // The user chose not to restore with fixes; the preview stays.
          setIsRestoring(false);
          return;
        }
        const updatedFlow = response.data;

        if (!updatedFlow.data) {
          throw new Error("Restored version contains no flow data");
        }

        queryClient.invalidateQueries({ queryKey: ["useGetFlowVersions"] });
        // The session shows the activation as the revisions it wrote.
        if (session) await session.pollNow();
        else applyFlowToCanvas(updatedFlow);
        // biome-ignore lint/suspicious/noExplicitAny: legacy
      } catch (err: any) {
        const conflict = versionConflictDetail(err);
        if (conflict && session) {
          // Another session wrote while this one read the token. The preview
          // stays open, and the session catches up for the next try.
          setErrorData({ title: t("multiplayer.restoreConflict") });
          setIsRestoring(false);
          void session.pollNow();
          return;
        }
        if (conflict) {
          // Someone saved after this editor loaded the flow: the restore would
          // replace their work unseen, so it is handled as any refused write.
          clearPreview();
          registerConflict(flowId, conflict);
          setIsRestoring(false);
          return;
        }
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
        useVersionPreviewStore.setState({ didRestore: true });
        clearPreview();
        setSuccessData(
          fixed
            ? {
                title: t("flowHistory.restore.withoutBrokenConnections"),
                list: fixed.map((violation) => violation.message),
              }
            : { title: t("success.versionRestored") },
        );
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
      registerConflict,
      setSuccessData,
      setErrorData,
      t,
    ],
  );

  return { restore, isRestoring };
}
