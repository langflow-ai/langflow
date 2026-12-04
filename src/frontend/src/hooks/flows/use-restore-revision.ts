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

/**
 * Make an earlier point in the flow's history its current state.
 *
 * The server replays the history itself rather than taking the graph back
 * from the editor: what the editor previewed has its secrets removed, and
 * saving that would blank them. The restore is recorded as new history, so
 * the state it replaces stays one step back in the timeline.
 *
 * A revision can break the edge rules in ways only the editor can fix, which
 * the server refuses with violations marked `client`. The restore is then
 * sent once more with the edge fixes the preview already shows for the edges
 * the server flagged (see edge-fixes); the server checks and applies them and
 * keeps the unfixed revision as a view-only version.
 */
export default function useRestoreRevision(flowId: string) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const clearPreview = useVersionPreviewStore((s) => s.clearPreview);
  const applyFlowToCanvas = useApplyFlowToCanvas();
  const registerConflict = useRegisterConflict();
  const [isRestoring, setIsRestoring] = useState(false);

  const restore = useCallback(
    async (revision: number, options?: { onSuccess?: () => void }) => {
      setIsRestoring(true);
      // In a multiplayer session the restore is checked against the flow this
      // session has caught up to, after its own edits are on the server.
      const session = liveSession(flowId);
      let headers = reviewedVersionHeaders(flowId);
      if (session) {
        const token = await session.versionToken();
        if (!token) {
          setErrorData({ title: t("multiplayer.restoreBusy") });
          setIsRestoring(false);
          return;
        }
        headers = { "If-Match": token };
      }
      const send = (fixes?: FlowOperation[], repair = false) =>
        api.post(
          `${getURL("FLOWS")}/${flowId}/revisions/${revision}/restore`,
          {
            ...(fixes && { fixes }),
            ...(repair && { repair_invalid_graph: true }),
          },
          { headers },
        );
      // Set inside `attempt`, so it is typed here, not narrowed to null.
      let fixed = null as GraphViolation[] | null;
      // The first refusal decides the one resend: the preview's fixes for the
      // edges only the client can fix, and, when the user agrees, the server's
      // fixes for the rest.
      const attempt = async (): Promise<Awaited<
        ReturnType<typeof send>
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
      try {
        const response = await attempt();
        if (!response) {
          // The user chose not to restore with fixes; the preview stays.
          setIsRestoring(false);
          return;
        }
        queryClient.invalidateQueries({ queryKey: ["useGetFlowRevisions"] });
        queryClient.invalidateQueries({ queryKey: ["useGetFlowVersions"] });
        // The session shows the restore as the revisions it wrote.
        if (session) await session.pollNow();
        else applyFlowToCanvas(response.data);
        // biome-ignore lint/suspicious/noExplicitAny: axios error shape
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
        const detail = err?.response?.data?.detail;
        setErrorData({
          title: t("errors.failedToRestoreVersion"),
          list: [detail?.message ?? detail ?? err?.message ?? "Unknown error"],
        });
        setIsRestoring(false);
        return;
      }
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
      } finally {
        setIsRestoring(false);
      }
    },
    [
      flowId,
      queryClient,
      applyFlowToCanvas,
      clearPreview,
      registerConflict,
      setErrorData,
      setSuccessData,
      t,
    ],
  );

  return { restore, isRestoring };
}
