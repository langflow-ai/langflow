import type { Edge, Node } from "@xyflow/react";
import type { AxiosError } from "axios";
import { handleMessageEvent } from "@/components/core/playgroundComponent/chat-view/utils/message-event-handler";
import {
  findLastBotMessage,
  updateMessageProperties,
} from "@/components/core/playgroundComponent/chat-view/utils/message-utils";
import { POLLING_MESSAGES } from "@/constants/constants";
import { performStreamingRequest } from "@/controllers/API/api";
import { persistMessageProperties } from "@/controllers/API/helpers/persist-message-properties";
import { transformBuildErrorMessages } from "@/customization/utils/custom-build-error-transform";
import {
  customBuildUrl,
  customCancelBuildUrl,
  customEventsUrl,
} from "@/customization/utils/custom-buildUtils";
import { customPollBuildEvents } from "@/customization/utils/custom-poll-build-events";
import { getFetchCredentials } from "@/customization/utils/get-fetch-credentials";
import { BuildStatus, EventDeliveryType } from "../constants/enums";
import { getVerticesOrder, postBuildVertex } from "../controllers/API";
import i18n from "../i18n";
import useAlertStore from "../stores/alertStore";
import useFlowStore from "../stores/flowStore";
import { useMessagesStore } from "../stores/messagesStore";
import { useRunInspectionStore } from "../stores/runInspectionStore";
import type { VertexBuildTypeAPI } from "../types/api";
import { isErrorLogType } from "../types/utils/typeCheckingUtils";
import type { VertexLayerElementType } from "../types/zustand/flow";
import { isOutputType } from "./reactflowUtils";
import { isStringArray, tryParseJson } from "./utils";

type BuildVerticesParams = {
  flowId: string; // Assuming FlowType is the type for your flow
  // biome-ignore lint/suspicious/noExplicitAny: legacy
  input_value?: any; // Replace any with the actual type if it's not any
  files?: string[];
  startNodeId?: string | null; // Assuming nodeId is of type string, and it's optional
  stopNodeId?: string | null; // Assuming nodeId is of type string, and it's optional
  onGetOrderSuccess?: () => void;
  onBuildUpdate?: (
    data: VertexBuildTypeAPI,
    status: BuildStatus,
    buildId: string,
  ) => void; // Replace any with the actual type if it's not any
  onBuildComplete?: (allNodesValid: boolean) => void;
  onBuildError?: (title, list, idList?: VertexLayerElementType[]) => void;
  onBuildStopped?: () => void;
  onBuildStart?: (idList: VertexLayerElementType[]) => void;
  onValidateNodes?: (nodes: string[]) => void;
  nodes?: Node[];
  edges?: Edge[];
  logBuilds?: boolean;
  session?: string;
  playgroundPage?: boolean;
  eventDelivery: EventDeliveryType;
};

// Events that can be processed synchronously (no await). These are batched
// together so React 18 commits all their Zustand state updates in one render.
export const BATCHABLE_EVENTS = new Set([
  "end_vertex",
  "build_start",
  "build_end",
]);

export const BATCH_YIELD_MS = 50;

function getInactiveVertexData(vertexId: string): VertexBuildTypeAPI {
  // Build VertexBuildTypeAPI
  const inactiveData = {
    results: {},
    outputs: {},
    messages: [],
    logs: {},
    inactive: true,
  };
  const inactiveVertexData = {
    id: vertexId,
    data: inactiveData,
    inactivated_vertices: null,
    run_id: "",
    next_vertices_ids: [],
    top_level_vertices: [],
    inactive_vertices: null,
    valid: false,
    params: null,
    messages: [],
    artifacts: null,
    timestamp: new Date().toISOString(),
  };

  return inactiveVertexData;
}

// biome-ignore lint/suspicious/noExplicitAny: legacy
function logFlowLoad(message: string, data?: any) {
  console.warn(`[FlowLoad] ${message}`, data || "");
}

export async function updateVerticesOrder(
  flowId: string,
  startNodeId?: string | null,
  stopNodeId?: string | null,
  nodes?: Node[],
  edges?: Edge[],
): Promise<{
  verticesLayers: VertexLayerElementType[][];
  verticesIds: string[];
  runId?: string;
  verticesToRun: string[];
}> {
  logFlowLoad("Updating vertices order");
  return new Promise(async (resolve, reject) => {
    const setErrorData = useAlertStore.getState().setErrorData;
    let orderResponse;
    try {
      orderResponse = await getVerticesOrder(
        flowId,
        startNodeId,
        stopNodeId,
        nodes,
        edges,
      );
      logFlowLoad("Got vertices order response:", orderResponse);
      // biome-ignore lint/suspicious/noExplicitAny: legacy
    } catch (error: any) {
      logFlowLoad("Error getting vertices order:", error);
      setErrorData({
        title: i18n.t("errors.missedFields"),
        list: [error.response?.data?.detail ?? "Unknown Error"],
      });
      useFlowStore.getState().setIsBuilding(false);
      throw new Error("Invalid components");
    }
    // orderResponse.data.ids,
    // for each id we need to build the VertexLayerElementType object as
    // {id: id, reference: id}
    const verticesLayers: Array<Array<VertexLayerElementType>> =
      orderResponse.data.ids.map((id: string) => {
        return [{ id: id, reference: id }];
      });

    const runId = orderResponse.data.run_id;
    const verticesToRun = orderResponse.data.vertices_to_run;

    useFlowStore
      .getState()
      .updateBuildStatus(verticesToRun, BuildStatus.TO_BUILD);

    const verticesIds = orderResponse.data.ids;
    useFlowStore.getState().updateVerticesBuild({
      verticesLayers,
      verticesIds,
      runId,
      verticesToRun,
    });
    resolve({ verticesLayers, verticesIds, runId, verticesToRun });
  });
}

export async function buildFlowVerticesWithFallback(
  params: BuildVerticesParams,
) {
  logFlowLoad("Starting flow load");
  try {
    // Use the event_delivery parameter directly
    return await buildFlowVertices({ ...params });
    // biome-ignore lint/suspicious/noExplicitAny: legacy
  } catch (e: any) {
    if (
      e.message === POLLING_MESSAGES.ENDPOINT_NOT_AVAILABLE ||
      e.message === POLLING_MESSAGES.STREAMING_NOT_SUPPORTED
    ) {
      // Fallback to polling
      return await buildFlowVertices({
        ...params,
        eventDelivery: EventDeliveryType.POLLING,
      });
    }
    throw e;
  }
}

async function pollBuildEvents(
  url: string,
  buildResults: Array<boolean>,
  callbacks: {
    onBuildStart?: (idList: VertexLayerElementType[]) => void;
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    onBuildUpdate?: (data: any, status: BuildStatus, buildId: string) => void;
    onBuildComplete?: (allNodesValid: boolean) => void;
    onBuildError?: (
      title: string,
      list: string[],
      idList?: VertexLayerElementType[],
    ) => void;
    onGetOrderSuccess?: () => void;
    onValidateNodes?: (nodes: string[]) => void;
  },
  abortController: AbortController,
): Promise<void> {
  return customPollBuildEvents(
    url,
    buildResults,
    callbacks,
    abortController,
    onEvent,
  );
}

export async function buildFlowVertices({
  flowId,
  input_value,
  files,
  startNodeId,
  stopNodeId,
  onGetOrderSuccess,
  onBuildUpdate,
  onBuildComplete,
  onBuildError,
  onBuildStopped,
  onBuildStart,
  onValidateNodes,
  nodes,
  edges,
  logBuilds,
  session,
  playgroundPage,
  eventDelivery,
}: BuildVerticesParams) {
  const inputs = {};

  let buildUrl = customBuildUrl(flowId, playgroundPage);

  const queryParams = new URLSearchParams();

  if (startNodeId) {
    queryParams.append("start_component_id", startNodeId);
  }
  if (stopNodeId) {
    queryParams.append("stop_component_id", stopNodeId);
  }
  if (logBuilds !== undefined) {
    queryParams.append("log_builds", logBuilds.toString());
  }

  queryParams.append(
    "event_delivery",
    eventDelivery ?? EventDeliveryType.STREAMING,
  );

  if (queryParams.toString()) {
    buildUrl = `${buildUrl}?${queryParams.toString()}`;
  }

  const postData = {};
  if (files) {
    postData["files"] = files;
  }
  if (nodes) {
    postData["data"] = {
      nodes,
      edges,
    };
  }
  if (typeof input_value !== "undefined") {
    inputs["input_value"] = input_value;
  }
  if (session) {
    inputs["session"] = session;
  }
  // Add client timestamp for accurate duration tracking
  inputs["client_request_time"] = Date.now();
  if (Object.keys(inputs).length > 0) {
    postData["inputs"] = inputs;
  }

  // Scope build_duration updates to this flow/session (fixes wrong session showing duration)
  useFlowStore.getState().setBuildingSession(flowId, session ?? null);

  try {
    // If event_delivery is direct, we'll stream from the build endpoint directly
    if (eventDelivery === EventDeliveryType.DIRECT) {
      const buildController = new AbortController();
      buildController.signal.addEventListener("abort", () => {
        onBuildStopped && onBuildStopped();
      });
      useFlowStore.getState().setBuildController(buildController);

      const buildResults: Array<boolean> = [];

      const eventCallbacks = {
        onBuildStart,
        onBuildUpdate,
        onBuildComplete,
        onBuildError,
        onGetOrderSuccess,
        onValidateNodes,
      };

      return performStreamingRequest({
        method: "POST",
        url: buildUrl,
        body: postData,
        onData: async (event) => {
          const type = event["event"];
          const data = event["data"];
          return onEvent(type, data, buildResults, eventCallbacks);
        },
        onDataBatch: (events) =>
          processBatchedEvents(events, buildResults, eventCallbacks, onEvent),
        onError: (statusCode) => {
          if (statusCode === 404) {
            throw new Error("Flow not found");
          }
          throw new Error("Error processing build events");
        },
        onNetworkError: (error: Error) => {
          if (error.name === "AbortError") {
            onBuildStopped && onBuildStopped();
            return;
          }
          onBuildError!("Error Building Component", [
            "Network error. Please check the connection to the server.",
          ]);
        },
        buildController,
      });
    }
  } catch (e) {
    console.error(e);
  }

  try {
    // Otherwise, use the existing two-step process (job_id + events endpoint)
    // First, start the build and get the job ID
    const buildResponse = await fetch(buildUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(postData),
      credentials: getFetchCredentials(),
    });

    if (!buildResponse.ok) {
      if (buildResponse.status === 404) {
        throw new Error("Flow not found");
      }
      let errorDetail = "Error starting build process";
      try {
        const errorData = await buildResponse.json();
        if (errorData.detail) {
          errorDetail = errorData.detail;
        }
      } catch (parseError) {
        console.debug("Could not parse error response body:", parseError);
      }
      throw new Error(errorDetail);
    }

    const { job_id } = await buildResponse.json();

    const cancelBuildUrl = customCancelBuildUrl(job_id, playgroundPage);

    // Get the buildController from flowStore
    const buildController = new AbortController();
    buildController.signal.addEventListener("abort", () => {
      try {
        fetch(cancelBuildUrl, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          credentials: getFetchCredentials(),
        });
      } catch (error) {
        console.error("Error canceling build:", error);
      }
    });
    useFlowStore.getState().setBuildController(buildController);
    // Then stream the events
    const eventsUrl = customEventsUrl(job_id, playgroundPage);
    const buildResults: Array<boolean> = [];

    if (eventDelivery === EventDeliveryType.STREAMING) {
      const eventCallbacks = {
        onBuildStart,
        onBuildUpdate,
        onBuildComplete,
        onBuildError,
        onGetOrderSuccess,
        onValidateNodes,
      };

      return performStreamingRequest({
        method: "GET",
        url: eventsUrl,
        onData: async (event) => {
          const type = event["event"];
          const data = event["data"];
          return onEvent(type, data, buildResults, eventCallbacks);
        },
        onDataBatch: (events) =>
          processBatchedEvents(events, buildResults, eventCallbacks, onEvent),
        onError: (statusCode) => {
          if (statusCode === 404) {
            throw new Error("Build job not found");
          }
          throw new Error("Error processing build events");
        },
        onNetworkError: (error: Error) => {
          if (error.name === "AbortError") {
            onBuildStopped && onBuildStopped();
            return;
          }
          onBuildError!("Error Building Component", [
            "Network error. Please check the connection to the server.",
          ]);
        },
        buildController,
      });
    } else {
      const callbacks = {
        onBuildStart,
        onBuildUpdate,
        onBuildComplete,
        onBuildError,
        onGetOrderSuccess,
        onValidateNodes,
      };
      return await pollBuildEvents(
        eventsUrl,
        buildResults,
        callbacks,
        buildController,
      );
    }
  } catch (error: unknown) {
    console.error("Build process error:", error);
    if (error instanceof Error && error.name === "AbortError") {
      onBuildStopped && onBuildStopped();
      return;
    }
    onBuildError!("Error Building Flow", [
      (error as Error).message ||
        "Langflow was not able to connect to the server. Please make sure your connection is working properly.",
    ]);
    throw error;
  }
}
/**
 * Synchronous handler for end_vertex events. Extracted so polling mode can
 * call it without `await` (which would create a microtask boundary and break
 * React 18's synchronous state-update batching).
 */
export function processEndVertexEvent(
  // biome-ignore lint/suspicious/noExplicitAny: legacy
  data: any,
  buildResults: boolean[],
  callbacks: {
    onBuildStart?: (idList: VertexLayerElementType[]) => void;
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    onBuildUpdate?: (data: any, status: BuildStatus, buildId: string) => void;
    onBuildError?: (
      title: string,
      list: string[],
      idList?: VertexLayerElementType[],
    ) => void;
  },
): boolean {
  const { onBuildUpdate, onBuildError, onBuildStart } = callbacks;
  const buildData = data.build_data;

  if (onBuildUpdate) {
    if (!buildData.valid) {
      const errorMessages = Object.keys(buildData.data.outputs).flatMap(
        (key) => {
          const outputs = buildData.data.outputs[key];
          if (Array.isArray(outputs)) {
            return outputs
              .filter((log) => isErrorLogType(log.message))
              .map((log) => log.message.errorMessage);
          }
          if (!isErrorLogType(outputs.message)) {
            return [];
          }
          return [outputs.message.errorMessage];
        },
      );
      onBuildError &&
        onBuildError(
          "Error Building Component",
          transformBuildErrorMessages(errorMessages),
          [{ id: buildData.id }],
        );
      onBuildUpdate(buildData, BuildStatus.ERROR, "");
      buildResults.push(false);
      return false;
    } else {
      onBuildUpdate(buildData, BuildStatus.BUILT, "");
      buildResults.push(true);
    }
  }

  // Check if this vertex is a ChatOutput - if so, save segment duration and reset timer
  const flowState = useFlowStore.getState();
  const node = flowState.nodes.find((n) => n.id === buildData.id);
  const nodeType = node?.data?.type as string | undefined;

  if (nodeType && isOutputType(nodeType) && flowState.buildStartTime) {
    const segmentDurationMs = Date.now() - flowState.buildStartTime;

    const found = findLastBotMessage();
    if (found && !found.message.properties?.build_duration) {
      const updatedProperties = {
        ...found.message.properties,
        build_duration: segmentDurationMs,
      };

      // Update React Query cache
      updateMessageProperties(found.message.id!, found.queryKey, {
        build_duration: segmentDurationMs,
      });

      // Update Zustand store (for shareable playground ChatMessage)
      const storeMsg = useMessagesStore
        .getState()
        .messages.find((m) => m.id === found.message.id);
      if (storeMsg) {
        useMessagesStore.getState().updateMessage({
          ...storeMsg,
          properties: {
            ...storeMsg.properties,
            build_duration: segmentDurationMs,
          },
        });
      }

      // Persist to DB (routes to correct endpoint automatically)
      persistMessageProperties(found.message.id!, {
        ...found.message,
        properties: updatedProperties,
      });
    } else if (!found) {
      // Fallback: find last bot message in Zustand store (shareable playground)
      const storeMessages = useMessagesStore.getState().messages;
      for (let i = storeMessages.length - 1; i >= 0; i--) {
        const msg = storeMessages[i];
        if (msg.sender === "Machine" && !msg.properties?.build_duration) {
          const updatedProperties = {
            ...msg.properties,
            build_duration: segmentDurationMs,
          };
          useMessagesStore.getState().updateMessage({
            ...msg,
            properties: updatedProperties,
          });
          if (msg.id) {
            persistMessageProperties(msg.id, { properties: updatedProperties });
          }
          break;
        }
      }
    }

    flowState.setBuildStartTime(Date.now());
  }

  // Single pass: clear all edge animations and set next-layer edges to running.
  const nextIds =
    buildData.next_vertices_ids && isStringArray(buildData.next_vertices_ids)
      ? buildData.next_vertices_ids
      : undefined;

  useFlowStore.getState().clearAndSetEdgesRunning(nextIds);

  if (nextIds) {
    useFlowStore.getState().setCurrentBuildingNodeId(nextIds);
  }

  if (buildData.next_vertices_ids) {
    useFlowStore
      .getState()
      .updateBuildStatus(buildData.next_vertices_ids, BuildStatus.TO_BUILD);
    if (onBuildStart) {
      onBuildStart(
        buildData.next_vertices_ids.map((id) => ({
          id: id,
          reference: id,
        })),
      );
    }
  }

  return true;
}

/**
 * Processes a batch of events, handling batchable events (end_vertex,
 * build_start, build_end) synchronously so React 18 batches all Zustand
 * state updates into a single render. Non-batchable events are processed
 * with await for their async side-effects.
 *
 * @returns true if all events succeeded, false if processing should stop.
 */
export async function processBatchedEvents(
  events: object[],
  buildResults: boolean[],
  callbacks: {
    onBuildStart?: (idList: VertexLayerElementType[]) => void;
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    onBuildUpdate?: (data: any, status: BuildStatus, buildId: string) => void;
    onBuildComplete?: (allNodesValid: boolean) => void;
    onBuildError?: (
      title: string,
      list: string[],
      idList?: VertexLayerElementType[],
    ) => void;
    onGetOrderSuccess?: () => void;
    onValidateNodes?: (nodes: string[]) => void;
  },
  onEventFallback: (
    type: string,
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    data: any,
    buildResults: boolean[],
    callbacks: object,
  ) => Promise<boolean>,
): Promise<boolean> {
  let hadBatchable = false;
  for (const event of events) {
    const type = event["event"] as string;
    const data = event["data"];

    if (BATCHABLE_EVENTS.has(type)) {
      let result: boolean;
      if (type === "end_vertex") {
        result = processEndVertexEvent(data, buildResults, callbacks);
      } else if (type === "build_start") {
        if (data?.id) {
          useFlowStore
            .getState()
            .updateBuildStatus([data.id], BuildStatus.BUILDING);
        } else {
          useFlowStore.getState().setBuildStartTime(Date.now());
        }
        result = true;
      } else {
        // build_end
        if (data?.id) {
          useFlowStore
            .getState()
            .updateBuildStatus([data.id], BuildStatus.BUILT);
        }
        result = true;
      }
      if (!result) return false;
      hadBatchable = true;
    } else {
      const result = await onEventFallback(type, data, buildResults, callbacks);
      if (!result) return false;
    }
  }
  if (hadBatchable) {
    await new Promise((resolve) => setTimeout(resolve, BATCH_YIELD_MS));
  }
  return true;
}

/**
 * Handles various build events and calls corresponding callbacks.
 *
 * @param {string} type - The event type.
 * @param {any} data - The event data.
 * @param {boolean[]} buildResults - Array tracking build results.
 * @param {Object} callbacks - Object containing callback functions.
 * @param {(idList: VertexLayerElementType[]) => void} [callbacks.onBuildStart] - Callback when vertices start building.
 * @param {(data: any, status: BuildStatus, buildId: string) => void} [callbacks.onBuildUpdate] - Callback for build updates.
 * @param {(allNodesValid: boolean) => void} [callbacks.onBuildComplete] - Callback when build completes.
 * @param {(title: string, list: string[], idList?: VertexLayerElementType[]) => void} [callbacks.onBuildError] - Callback on build errors.
 * @param {() => void} [callbacks.onGetOrderSuccess] - Callback for successful ordering.
 * @param {(nodes: string[]) => void} [callbacks.onValidateNodes] - Callback to validate nodes.
 * @param {(lock: boolean) => void} [callbacks.setLockChat] - Callback to lock/unlock chat.
 * @returns {Promise<boolean>} Promise that resolves to true if the event was handled successfully.
 */
export async function onEvent(
  type: string,
  // biome-ignore lint/suspicious/noExplicitAny: legacy
  data: any,
  buildResults: boolean[],
  callbacks: {
    onBuildStart?: (idList: VertexLayerElementType[]) => void;
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    onBuildUpdate?: (data: any, status: BuildStatus, buildId: string) => void;
    onBuildComplete?: (allNodesValid: boolean) => void;
    onBuildError?: (
      title: string,
      list: string[],
      idList?: VertexLayerElementType[],
    ) => void;
    onGetOrderSuccess?: () => void;
    onValidateNodes?: (nodes: string[]) => void;
  },
): Promise<boolean> {
  const {
    onBuildStart,
    onBuildUpdate,
    onBuildComplete,
    onBuildError,
    onGetOrderSuccess,
    onValidateNodes,
  } = callbacks;

  const onStartVertices = (ids: Array<string>) => {
    useFlowStore.getState().updateBuildStatus(ids, BuildStatus.TO_BUILD);
    if (onBuildStart) {
      onBuildStart(ids.map((id) => ({ id: id, reference: id })));
    }
  };

  switch (type) {
    case "vertices_sorted": {
      const verticesToRun = data.to_run;
      const verticesIds = data.ids;
      // The ID the server records this run's components under. Servers older
      // than the run inspector leave it out.
      const runId: string | undefined =
        typeof data.run_id === "string" && data.run_id
          ? data.run_id
          : undefined;

      onStartVertices(verticesIds);

      const verticesLayers: Array<Array<VertexLayerElementType>> =
        verticesIds.map((id: string) => [{ id: id, reference: id }]);

      useFlowStore.getState().updateVerticesBuild({
        verticesLayers,
        verticesIds,
        runId,
        verticesToRun,
      });
      const { currentFlow, playgroundPage } = useFlowStore.getState();
      if (runId && currentFlow?.id && !playgroundPage) {
        useRunInspectionStore.getState().noteLiveRun(currentFlow.id, runId);
      }
      if (onValidateNodes) {
        try {
          onValidateNodes(data.to_run);
          if (onGetOrderSuccess) onGetOrderSuccess();
          useFlowStore.getState().setIsBuilding(true);
          return true;
        } catch (_e) {
          useFlowStore.getState().setIsBuilding(false);
          return false;
        }
      }
      return true;
    }
    case "end_vertex": {
      return processEndVertexEvent(data, buildResults, {
        onBuildUpdate,
        onBuildError,
        onBuildStart,
      });
    }
    case "build_start": {
      // There are two types of build_start events:
      // 1. General build start (no data.id) - set the timer origin
      // 2. Per-vertex build start (with data.id) - just update status
      if (!data?.id) {
        useFlowStore.getState().setBuildStartTime(Date.now());
        return true;
      }
      // Per-vertex build_start - update status (handled by second case below)
      useFlowStore
        .getState()
        .updateBuildStatus([data.id], BuildStatus.BUILDING);
      return true;
    }
    case "add_message": {
      // Handle message events through chat-view utilities
      const handled = handleMessageEvent(type, data);
      if (handled) return true;
      break;
    }
    case "token":
    case "remove_message": {
      // Handle message events through chat-view utilities
      const handled = handleMessageEvent(type, data);
      if (handled) return true;
      break;
    }
    case "end": {
      const allNodesValid = buildResults.every((result) => result);
      if (data?.build_duration != null) {
        const durationMs = data.build_duration * 1000;
        const flowState = useFlowStore.getState();
        flowState.setBuildDuration(durationMs);

        // Only set build_duration on last message of the current build session
        // (nested agents set their own segment duration in add_message)
        const found = findLastBotMessage(
          flowState.buildingFlowId ?? undefined,
          flowState.buildingSessionId ?? undefined,
        );
        if (found && !found.message.properties?.build_duration) {
          updateMessageProperties(found.message.id!, found.queryKey, {
            build_duration: durationMs,
          });
          persistMessageProperties(found.message.id!, {
            ...found.message,
            properties: {
              ...found.message.properties,
              build_duration: durationMs,
            },
          });
        }
      }
      onBuildComplete && onBuildComplete(allNodesValid);
      useFlowStore.getState().setIsBuilding(false);
      return true;
    }
    case "error": {
      // Handle error message through chat-view utilities
      handleMessageEvent(type, data);
      // Use a falsy check to correctly determine if the source ID is missing.
      if (data?.category === "error" && !data?.properties?.source?.id) {
        onBuildError && onBuildError("Error Building Flow", [data.text]);
      }
      buildResults.push(false);
      return true;
    }
    case "build_end": {
      if (!data?.id) {
        console.error("[buildUtils] Received build_end event without id", data);
        break;
      }
      useFlowStore.getState().updateBuildStatus([data.id], BuildStatus.BUILT);
      break;
    }
    case "log": {
      const { component_id, output, name, message, type: logType } = data ?? {};
      if (!component_id || !output) {
        console.error(
          "[buildUtils] Received malformed log event; missing component_id or output",
          data,
        );
        break;
      }
      useFlowStore.getState().appendLogToFlowPool(component_id, output, {
        name,
        message,
        type: logType,
      });
      break;
    }
    default:
      return true;
  }
  return true;
}

export async function buildVertices({
  flowId,
  input_value,
  files,
  startNodeId,
  stopNodeId,
  onGetOrderSuccess,
  onBuildUpdate,
  onBuildComplete,
  onBuildError,
  onBuildStart,
  onValidateNodes,
  nodes,
  edges,
}: BuildVerticesParams) {
  // if startNodeId and stopNodeId are provided
  // something is wrong
  if (startNodeId && stopNodeId) {
    return;
  }
  const verticesOrderResponse = await updateVerticesOrder(
    flowId,
    startNodeId,
    stopNodeId,
    nodes,
    edges,
  );
  if (onValidateNodes) {
    try {
      onValidateNodes(verticesOrderResponse.verticesToRun);
    } catch (_e) {
      useFlowStore.getState().setIsBuilding(false);
      return;
    }
  }
  if (onGetOrderSuccess) onGetOrderSuccess();
  const verticesBuild = useFlowStore.getState().verticesBuild;

  const verticesIds = verticesBuild?.verticesIds!;
  const _verticesLayers = verticesBuild?.verticesLayers!;
  const runId = verticesBuild?.runId!;
  let stop = false;

  useFlowStore.getState().updateBuildStatus(verticesIds, BuildStatus.TO_BUILD);
  useFlowStore.getState().setIsBuilding(true);
  let currentLayerIndex = 0; // Start with the first layer
  // Set each vertex state to building
  const buildResults: Array<boolean> = [];

  // Build each layer
  while (
    currentLayerIndex <
    (useFlowStore.getState().verticesBuild?.verticesLayers! || []).length
  ) {
    // Get the current layer
    const currentLayer =
      useFlowStore.getState().verticesBuild?.verticesLayers![currentLayerIndex];
    // If there are no more layers, we are done
    if (!currentLayer) {
      if (onBuildComplete) {
        const allNodesValid = buildResults.every((result) => result);
        onBuildComplete(allNodesValid);
        useFlowStore.getState().setIsBuilding(false);
      }
      return;
    }
    // If there is a callback for the start of the build, call it
    if (onBuildStart) onBuildStart(currentLayer);
    // Build each vertex in the current layer
    await Promise.all(
      currentLayer.map(async (element) => {
        // Check if id is in the list of inactive nodes
        if (
          !useFlowStore
            .getState()
            .verticesBuild?.verticesIds.includes(element.id) &&
          !useFlowStore
            .getState()
            .verticesBuild?.verticesIds.includes(element.reference ?? "") &&
          onBuildUpdate
        ) {
          // If it is, skip building and set the state to inactive
          if (element.id) {
            onBuildUpdate(
              getInactiveVertexData(element.id),
              BuildStatus.INACTIVE,
              runId,
            );
          }
          if (element.reference) {
            onBuildUpdate(
              getInactiveVertexData(element.reference),
              BuildStatus.INACTIVE,
              runId,
            );
          }
          buildResults.push(false);
          return;
        }

        // Build the vertex
        await buildVertex({
          flowId,
          id: element.id,
          input_value,
          files,
          onBuildUpdate: (data: VertexBuildTypeAPI, status: BuildStatus) => {
            if (onBuildUpdate) onBuildUpdate(data, status, runId);
          },
          onBuildError,
          verticesIds,
          buildResults,
          stopBuild: () => {
            stop = true;
          },
        });
        if (stop) {
          return;
        }
      }),
    );
    // Once the current layer is built, move to the next layer
    currentLayerIndex += 1;

    if (stop) {
      break;
    }
  }
  if (onBuildComplete) {
    const allNodesValid = buildResults.every((result) => result);
    onBuildComplete(allNodesValid);
    useFlowStore.getState().setIsBuilding(false);
  }
}

async function buildVertex({
  flowId,
  id,
  input_value,
  files,
  onBuildUpdate,
  onBuildError,
  verticesIds,
  buildResults,
  stopBuild,
}: {
  flowId: string;
  id: string;
  input_value: string;
  files?: string[];
  // biome-ignore lint/suspicious/noExplicitAny: legacy
  onBuildUpdate?: (data: any, status: BuildStatus) => void;
  onBuildError?: (title, list, idList: VertexLayerElementType[]) => void;
  verticesIds: string[];
  buildResults: boolean[];
  stopBuild: () => void;
}) {
  try {
    const buildRes = await postBuildVertex(flowId, id, input_value, files);

    const buildData: VertexBuildTypeAPI = buildRes.data;
    if (onBuildUpdate) {
      if (!buildData.valid) {
        // lots is a dictionary with the key the output field name and the value the log object
        // logs: { [key: string]: { message: any; type: string }[] };
        const errorMessages = Object.keys(buildData.data.outputs).map((key) => {
          const outputs = buildData.data.outputs[key];
          if (Array.isArray(outputs)) {
            return outputs
              .filter((log) => isErrorLogType(log.message))
              .map((log) => log.message.errorMessage);
          }
          if (!isErrorLogType(outputs.message)) {
            return [];
          }
          return [outputs.message.errorMessage];
        });
        onBuildError!(
          "Error Building Component",
          transformBuildErrorMessages(errorMessages.flat()),
          verticesIds.map((id) => ({ id })),
        );
        stopBuild();
        onBuildUpdate(buildData, BuildStatus.ERROR);
      } else {
        onBuildUpdate(buildData, BuildStatus.BUILT);
      }
    }
    buildResults.push(buildData.valid);
  } catch (error) {
    console.error(error);
    let errorMessage: string | string[] =
      // biome-ignore lint/suspicious/noExplicitAny: legacy
      (error as AxiosError<any>).response?.data?.detail ||
      // biome-ignore lint/suspicious/noExplicitAny: legacy
      (error as AxiosError<any>).response?.data?.message ||
      "An unexpected error occurred while building the Component. Please try again.";
    errorMessage = tryParseJson(errorMessage as string) ?? errorMessage;
    if (!Array.isArray(errorMessage)) {
      errorMessage = [errorMessage];
    }
    onBuildError!(
      "Error Building Component",
      transformBuildErrorMessages(errorMessage),
      verticesIds.map((id) => ({ id })),
    );
    buildResults.push(false);
    stopBuild();
  }
}
