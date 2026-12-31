import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import i18n from "@/i18n";
import useAlertStore from "@/stores/alertStore";

const POLL_INTERVAL = 5000;
const SHOWN_MEMORY_SECONDS = 120;

type FinishedFlow = { id: string; name: string | null; finished_at: number };
type FinishedFlowsResponse = { flows: FinishedFlow[]; now: number };

const isOpenOnScreen = (flowId: string) =>
  window.location.pathname.includes(`/flow/${flowId}`);

/**
 * Tells the person, on any signed-in page, when an outside agent finished its
 * work on one of their flows. The flow open on screen is left out: its canvas
 * already shows a summary of what the agent changed.
 */
export function useAgentFinishedNotices(): void {
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const queryClient = useQueryClient();
  // A ref keeps an unstable QueryClient reference out of the effect's deps.
  const queryClientRef = useRef(queryClient);
  queryClientRef.current = queryClient;

  useEffect(() => {
    let cursor: number | null = null;
    let polling = false;
    let stopped = false;
    // The cursor trails the server clock, so a recent end can come back.
    const shown = new Map<string, number>();

    const unseen = (flows: FinishedFlow[], now: number) => {
      for (const [key, finishedAt] of shown) {
        if (finishedAt < now - SHOWN_MEMORY_SECONDS) shown.delete(key);
      }
      return flows.filter((flow) => {
        const key = `${flow.id}:${flow.finished_at}`;
        if (shown.has(key)) return false;
        shown.set(key, flow.finished_at);
        return true;
      });
    };

    const announce = (flows: FinishedFlow[]) => {
      const elsewhere = flows.filter((flow) => !isOpenOnScreen(flow.id));
      for (const flow of elsewhere) {
        if (flow.name) {
          setSuccessData({
            title: i18n.t("agentActivity.finishedOn", { name: flow.name }),
          });
        }
      }
      if (elsewhere.some((flow) => !flow.name)) {
        setSuccessData({ title: i18n.t("agentActivity.finished") });
      }
    };

    const poll = async () => {
      if (polling || document.visibilityState === "hidden") return;
      polling = true;
      try {
        const { data } = await api.get<FinishedFlowsResponse>(
          `${getURL("FLOWS")}/events/finished`,
          { params: cursor === null ? {} : { since: cursor } },
        );
        if (stopped) return;
        cursor = data.now;
        const fresh = unseen(data.flows, data.now);
        if (fresh.length === 0) return;
        queryClientRef.current.invalidateQueries({
          queryKey: ["useGetFolder"],
        });
        announce(fresh);
      } catch (error) {
        console.warn(
          "[useAgentFinishedNotices] Poll failed (will retry):",
          error,
        );
      } finally {
        polling = false;
      }
    };

    poll();
    const interval = setInterval(poll, POLL_INTERVAL);
    return () => {
      stopped = true;
      clearInterval(interval);
    };
  }, [setSuccessData]);
}
