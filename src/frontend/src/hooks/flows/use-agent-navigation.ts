import { useEffect, useRef } from "react";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import i18n from "@/i18n";
import useAlertStore from "@/stores/alertStore";
import { useUtilityStore } from "@/stores/utilityStore";
import { agentPagePath } from "./agent-page-paths";

const POLL_INTERVAL = 3000;

type NavigationRequest = {
  id: string;
  page: string;
  flow_id: string | null;
};
type PendingNavigation = { requests: NavigationRequest[] };

/**
 * Opens the page an outside agent asked for, in the Langflow tab the person has in
 * view. Every tab in view polls, and only the first to claim a request acts on it.
 */
export function useAgentNavigation(): void {
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const navigate = useCustomNavigate();
  // The navigate function changes with the route; a ref keeps the poll running across pages.
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;

  useEffect(() => {
    let polling = false;
    let stopped = false;
    const base = `${getURL("FLOWS")}/events/navigation`;

    const take = async (request: NavigationRequest) => {
      const path = agentPagePath(request.page, request.flow_id, {
        evals: useUtilityStore.getState().featureFlags.evals === true,
      });
      try {
        await api.post(`${base}/${request.id}/claim`, {
          outcome: path ? "opened" : "unavailable",
        });
      } catch {
        // Another tab took it first, or it expired.
        return;
      }
      if (stopped || !path) return;
      navigateRef.current(path);
      setSuccessData({ title: i18n.t("agentActivity.openedPage") });
    };

    const poll = async () => {
      if (polling || document.visibilityState !== "visible") return;
      polling = true;
      try {
        const { data } = await api.get<PendingNavigation>(base);
        for (const request of data.requests) {
          if (stopped) return;
          await take(request);
        }
      } catch (error) {
        console.warn("[useAgentNavigation] Poll failed (will retry):", error);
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
