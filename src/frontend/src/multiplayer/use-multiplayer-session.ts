import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import useAlertStore from "@/stores/alertStore";
import useAuthStore from "@/stores/authStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useMultiplayerStore from "@/stores/multiplayerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import { FlowActivity } from "./activity";
import { ActivityHistory } from "./activity-history";
import { canvasView } from "./canvas-view";
import { MultiplayerSession } from "./session";
import { httpTransport } from "./transport";

/**
 * The editor of a flow is a multiplayer session when the server supports it:
 * edits go out as operation batches and remote edits come in by polling. When
 * the server answers 501 (no PostgreSQL, or the flow history is off), the
 * editor keeps saving whole flows.
 */
export default function useMultiplayerSession(): void {
  const { t } = useTranslation();
  const viewerId = useAuthStore((state) => state.userData?.id);
  const currentFlowId = useFlowsManagerStore((state) => state.currentFlowId);
  const loadedFlowId = useFlowStore((state) => state.currentFlow?.id);
  const flowId =
    currentFlowId && loadedFlowId === currentFlowId ? currentFlowId : null;

  useEffect(() => {
    if (!flowId) return;
    const loaded = useFlowsManagerStore.getState().currentFlow;
    const session = new MultiplayerSession({
      flowId,
      transport: httpTransport(() => {
        const flow = useFlowStore.getState().currentFlow;
        return {
          name: flow?.name ?? "Flow",
          description: flow?.description,
          folder_id: flow?.folder_id,
        };
      }),
      view: canvasView(),
      loadedRevision: loaded?.id === flowId ? loaded.current_revision : null,
    });

    const activity = new FlowActivity(flowId, (snapshot) =>
      useMultiplayerStore.getState().setActivity(snapshot),
    );
    const history = new ActivityHistory(flowId, (operations, initial) => {
      if (initial) activity.reset(operations);
      else activity.receive(operations, viewerId);
    });
    const unsubscribe = session.subscribe((snapshot) => {
      useMultiplayerStore.getState().setSnapshot(snapshot);
      if (session.active) history.observe(snapshot.revision);
      // With every edit on the server, the canvas is the saved flow: nothing
      // is left for a save on leaving the page.
      if (session.settled && session.active) {
        const live = useFlowStore.getState().currentFlow;
        if (live?.id === flowId)
          useFlowsManagerStore.setState({ currentFlow: live });
      }
    });
    const unsubscribeEvents = session.onEvent((event) => {
      if (event.type === "backup") {
        useAlertStore.getState().setNoticeData({
          title: t("multiplayer.backupSaved", { name: event.name }),
        });
      }
    });
    // The history preview hands the canvas back with the flow as it was when
    // the preview opened; show the local copy again.
    const unsubscribePreview = useVersionPreviewStore.subscribe(
      (state, previous) => {
        if (previous.previewLabel !== null && state.previewLabel === null)
          session.resume();
      },
    );
    const onVisible = () => {
      session.schedulePoll();
      if (document.visibilityState === "visible") {
        if (session.active) activity.refresh();
        void session.pollNow();
      }
    };
    document.addEventListener("visibilitychange", onVisible);

    let disposed = false;
    session
      .start()
      .then((live) => {
        if (disposed) return;
        useMultiplayerStore.getState().setSession(live ? session : null);
      })
      .catch((error) => {
        console.error("Could not join the flow for multiplayer editing", error);
        session.stop();
      });

    return () => {
      disposed = true;
      document.removeEventListener("visibilitychange", onVisible);
      unsubscribePreview();
      unsubscribeEvents();
      history.stop();
      activity.stop();
      unsubscribe();
      session.stop();
      const store = useMultiplayerStore.getState();
      if (store.activity?.flowId === flowId) store.setActivity(null);
      if (store.session === session) {
        store.setSession(null);
        store.setSnapshot(null);
      }
    };
  }, [flowId, t, viewerId]);
}
