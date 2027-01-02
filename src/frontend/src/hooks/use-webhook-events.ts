/**
 * Hook for real-time build events of runs started outside the canvas, via
 * Server-Sent Events (SSE): webhook calls, and API runs by the flow's owner,
 * such as an agent's run_flow.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { BuildStatus } from "@/constants/enums";
import { BASE_URL_API } from "@/customization/config-constants";
import useAuthStore from "@/stores/authStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { VertexBuildTypeAPI } from "@/types/api";
import type { FlowType } from "@/types/flow";
import type { VertexLayerElementType } from "@/types/zustand/flow";
import { WEBHOOK_COMPONENT } from "@/utils/componentConstraints";
import { isTriggerComponent } from "@/utils/trigger-component";

// The server sends a heartbeat every 30 s while idle. A proxy can keep a dead
// stream looking open after the server restarts, so a longer silence means the
// page reconnects; a stream the server closed is retried shortly.
const STALE_STREAM_MS = 45_000;
const RETRY_CLOSED_STREAM_MS = 5_000;
const EVENT_SOURCE_CLOSED = 2;

const SSE_EVENTS = {
  CONNECTED: "connected",
  VERTICES_SORTED: "vertices_sorted",
  BUILD_START: "build_start",
  END_VERTEX: "end_vertex",
  END: "end",
  ERROR: "error",
  HEARTBEAT: "heartbeat",
} as const;

function handleVerticesSorted(event: MessageEvent): void {
  const data = JSON.parse(event.data);
  const verticesIds = data.ids;
  const verticesToRun = data.to_run;

  const verticesLayers: VertexLayerElementType[][] = verticesIds.map(
    (id: string) => [{ id, reference: id }],
  );

  const store = useFlowStore.getState();
  store.updateVerticesBuild({
    verticesLayers,
    verticesIds,
    verticesToRun,
    runId: data.run_id,
  });
  store.updateBuildStatus(verticesIds, BuildStatus.TO_BUILD);
  store.setIsBuilding(true);
}

function handleBuildStart(event: MessageEvent): void {
  const data = JSON.parse(event.data);
  const ids = [data.id];

  const store = useFlowStore.getState();
  store.updateBuildStatus(ids, BuildStatus.BUILDING);
  store.updateEdgesRunningByNodes(ids, true);
  store.setCurrentBuildingNodeId(ids);
}

function handleEndVertex(event: MessageEvent): void {
  const data = JSON.parse(event.data);
  const buildData: VertexBuildTypeAPI = data.build_data;
  const store = useFlowStore.getState();

  if (
    buildData.inactivated_vertices &&
    buildData.inactivated_vertices.length > 0
  ) {
    store.removeFromVerticesBuild(buildData.inactivated_vertices);
    store.updateBuildStatus(
      buildData.inactivated_vertices,
      BuildStatus.INACTIVE,
    );
  }

  store.addDataToFlowPool(
    { ...buildData, run_id: data.run_id || "" },
    buildData.id,
  );

  const buildStatus = buildData.valid ? BuildStatus.BUILT : BuildStatus.ERROR;
  store.updateBuildStatus([buildData.id], buildStatus);
  store.clearEdgesRunningByNodes();

  if (buildData.next_vertices_ids && buildData.next_vertices_ids.length > 0) {
    store.setCurrentBuildingNodeId(buildData.next_vertices_ids);
    store.updateEdgesRunningByNodes(buildData.next_vertices_ids, true);
    store.updateBuildStatus(buildData.next_vertices_ids, BuildStatus.TO_BUILD);
  }
}

function failedBuild(
  id: string,
  error: string,
  runId: string,
): VertexBuildTypeAPI {
  return {
    id,
    run_id: runId,
    inactivated_vertices: null,
    next_vertices_ids: [],
    top_level_vertices: [],
    valid: false,
    data: {
      results: {},
      outputs: {
        error: {
          type: "error",
          message: { errorMessage: error, stackTrace: "" },
        },
      },
      logs: {},
      messages: [],
    },
    timestamp: new Date().toISOString(),
    params: null,
    messages: [],
    artifacts: null,
  };
}

function handleEnd(event: MessageEvent): void {
  const data = JSON.parse(event.data);
  const store = useFlowStore.getState();

  store.setIsBuilding(false);
  store.clearEdgesRunningByNodes();
  store.setCurrentBuildingNodeId([]);

  if (data.success) {
    store.setBuildInfo({ success: true });
  } else {
    const error = data.error || "Build failed";
    // A component that fails sends no end_vertex, so it would keep spinning after the run ended.
    const unfinished = Object.entries(store.flowBuildStatus)
      .filter(([, { status }]) => status === BuildStatus.BUILDING)
      .map(([id]) => id);
    for (const id of unfinished) {
      store.addDataToFlowPool(failedBuild(id, error, data.run_id || ""), id);
    }
    store.updateBuildStatus(unfinished, BuildStatus.ERROR);
    store.setBuildInfo({
      error: [error],
      success: false,
    });
  }
}

function handleError(eventOrError: Event): void {
  const messageEvent = eventOrError as MessageEvent;
  if (!messageEvent.data) {
    return;
  }

  try {
    JSON.parse(messageEvent.data);
    const store = useFlowStore.getState();
    store.setIsBuilding(false);
    store.clearEdgesRunningByNodes();
  } catch {
    // SSE connection error rather than a data event
  }
}

function hasWebhookComponent(flow: FlowType | undefined): boolean {
  if (!flow?.data?.nodes) {
    return false;
  }
  return flow.data.nodes.some(
    (node) =>
      node.type !== "noteNode" &&
      node.data?.type === WEBHOOK_COMPONENT &&
      !isTriggerComponent(node.data.node, node.data.type),
  );
}

export function useWebhookEvents() {
  const currentFlow = useFlowsManagerStore((state) => state.currentFlow);
  const apiKey = useAuthStore((state) => state.apiKey);
  const eventSourceRef = useRef<EventSource | null>(null);

  // Memoize webhook check to avoid reconnecting on every render
  const flowHasWebhook = useMemo(
    () => hasWebhookComponent(currentFlow),
    [currentFlow?.data?.nodes],
  );
  const tabVisible = useTabVisible();
  // A webhook can fire at any time; an API run only matters to a canvas in
  // view, and each open stream holds one of the browser's few connections.
  const listening = flowHasWebhook || tabVisible;
  const [connection, setConnection] = useState(0);
  const reconnect = useCallback(() => setConnection((n) => n + 1), []);

  useEffect(() => {
    if (!currentFlow?.id || !listening) {
      return;
    }

    const flowIdentifier = currentFlow.endpoint_name || currentFlow.id;
    let sseUrl = `${BASE_URL_API}webhook-events/${flowIdentifier}`;

    if (apiKey) {
      sseUrl += `?x-api-key=${encodeURIComponent(apiKey)}`;
    }

    const eventSource = new EventSource(sseUrl, { withCredentials: true });
    eventSourceRef.current = eventSource;

    let watchdog: ReturnType<typeof setTimeout> | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const heard = () => {
      clearTimeout(watchdog);
      watchdog = setTimeout(reconnect, STALE_STREAM_MS);
    };
    heard();

    eventSource.onerror = () => {
      if (eventSource.readyState === EVENT_SOURCE_CLOSED) {
        clearTimeout(watchdog);
        retry = setTimeout(reconnect, RETRY_CLOSED_STREAM_MS);
      }
    };
    for (const type of [
      SSE_EVENTS.CONNECTED,
      SSE_EVENTS.HEARTBEAT,
      SSE_EVENTS.VERTICES_SORTED,
      SSE_EVENTS.BUILD_START,
      SSE_EVENTS.END_VERTEX,
      SSE_EVENTS.END,
    ]) {
      eventSource.addEventListener(type, heard);
    }

    eventSource.addEventListener(
      SSE_EVENTS.VERTICES_SORTED,
      handleVerticesSorted,
    );
    eventSource.addEventListener(SSE_EVENTS.BUILD_START, handleBuildStart);
    eventSource.addEventListener(SSE_EVENTS.END_VERTEX, handleEndVertex);
    eventSource.addEventListener(SSE_EVENTS.END, handleEnd);
    eventSource.addEventListener(SSE_EVENTS.ERROR, handleError);
    // EventSource also fires "error" for its own connection failures; only the server's says it is alive.
    eventSource.addEventListener(SSE_EVENTS.ERROR, (event: Event) => {
      if (event instanceof MessageEvent) heard();
    });

    return () => {
      clearTimeout(watchdog);
      clearTimeout(retry);
      if (eventSourceRef.current) {
        eventSourceRef.current.close();
        eventSourceRef.current = null;
      }
    };
  }, [
    currentFlow?.id,
    currentFlow?.endpoint_name,
    apiKey,
    listening,
    connection,
    reconnect,
  ]);
}

function useTabVisible(): boolean {
  const [visible, setVisible] = useState(
    () => document.visibilityState === "visible",
  );
  useEffect(() => {
    const onChange = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  return visible;
}
