import { act, cleanup, renderHook } from "@testing-library/react";
import { BuildStatus } from "@/constants/enums";
import { BASE_URL_API } from "@/customization/config-constants";
import useFlowStore from "@/stores/flowStore";
import { useWebhookEvents } from "../use-webhook-events";

type TestNode = {
  id: string;
  data?: {
    type?: string;
    node?: { template: { signed_requests: { value: boolean } } };
  } | null;
};
type TestFlow = {
  id: string;
  data?: { nodes?: TestNode[] } | null;
};

let currentFlow: TestFlow | undefined;

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (selector: (state: { currentFlow?: TestFlow }) => unknown) =>
    selector({ currentFlow }),
}));

jest.mock("@/stores/authStore", () => ({
  __esModule: true,
  default: (selector: (state: { apiKey: null }) => unknown) =>
    selector({ apiKey: null }),
}));

jest.mock("@/stores/flowStore", () => ({ __esModule: true, default: {} }));

const eventSource: {
  addEventListener: jest.Mock;
  close: jest.Mock;
  onerror: (() => void) | null;
  readyState: number;
} = {
  addEventListener: jest.fn(),
  close: jest.fn(),
  onerror: null,
  readyState: 1,
};

function listenerFor(type: string): (event?: Event) => void {
  const call = [...eventSource.addEventListener.mock.calls]
    .reverse()
    .find(([name]) => name === type);
  return call[1];
}
const createEventSource = jest.fn(() => eventSource);
const originalEventSource = Object.getOwnPropertyDescriptor(
  globalThis,
  "EventSource",
);

beforeEach(() => {
  jest.clearAllMocks();
  eventSource.readyState = 1;
  currentFlow = undefined;
  Object.defineProperty(globalThis, "EventSource", {
    configurable: true,
    value: createEventSource,
  });
});

afterEach(() => {
  cleanup();
  jest.restoreAllMocks();
  if (originalEventSource) {
    Object.defineProperty(globalThis, "EventSource", originalEventSource);
  } else {
    Reflect.deleteProperty(globalThis, "EventSource");
  }
});

function setTabVisibility(state: DocumentVisibilityState) {
  jest.spyOn(document, "visibilityState", "get").mockReturnValue(state);
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
}

describe("while the tab is in view", () => {
  beforeEach(() => setTabVisibility("visible"));

  // An agent's API run of the flow shows on the canvas the person is looking at.
  it("subscribes to any open flow, with or without a Webhook", () => {
    currentFlow = { id: "flow", data: { nodes: [] } };

    renderHook(() => useWebhookEvents());

    expect(createEventSource).toHaveBeenCalledWith(
      `${BASE_URL_API}webhook-events/flow`,
      { withCredentials: true },
    );
  });

  it("does not subscribe before a flow is open", () => {
    renderHook(() => useWebhookEvents());

    expect(createEventSource).not.toHaveBeenCalled();
  });

  // A proxy can keep a dead stream looking open after the server restarts;
  // the server's heartbeat is how the page tells.
  describe("when the stream goes quiet or closes", () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    it("reconnects after a long silence", () => {
      currentFlow = { id: "flow", data: { nodes: [] } };
      renderHook(() => useWebhookEvents());

      act(() => {
        jest.advanceTimersByTime(45_000);
      });

      expect(eventSource.close).toHaveBeenCalledTimes(1);
      expect(createEventSource).toHaveBeenCalledTimes(2);
    });

    it("stays on the same stream while heartbeats arrive", () => {
      currentFlow = { id: "flow", data: { nodes: [] } };
      renderHook(() => useWebhookEvents());

      act(() => {
        jest.advanceTimersByTime(30_000);
        listenerFor("heartbeat")();
        jest.advanceTimersByTime(30_000);
      });

      expect(createEventSource).toHaveBeenCalledTimes(1);
    });

    it("counts an error the server sends as a sign of life", () => {
      currentFlow = { id: "flow", data: { nodes: [] } };
      renderHook(() => useWebhookEvents());

      act(() => {
        jest.advanceTimersByTime(30_000);
        listenerFor("error")(new MessageEvent("error", { data: "{}" }));
        jest.advanceTimersByTime(30_000);
      });

      expect(createEventSource).toHaveBeenCalledTimes(1);
    });

    it("does not count the browser's own connection errors as a sign of life", () => {
      currentFlow = { id: "flow", data: { nodes: [] } };
      renderHook(() => useWebhookEvents());

      act(() => {
        jest.advanceTimersByTime(30_000);
        listenerFor("error")(new Event("error"));
        jest.advanceTimersByTime(15_000);
      });

      expect(createEventSource).toHaveBeenCalledTimes(2);
    });

    it("tries again shortly after the server closes the stream", () => {
      currentFlow = { id: "flow", data: { nodes: [] } };
      renderHook(() => useWebhookEvents());

      act(() => {
        eventSource.readyState = 2;
        eventSource.onerror?.();
        jest.advanceTimersByTime(5_000);
      });

      expect(createEventSource).toHaveBeenCalledTimes(2);
    });
  });

  it("lets go when the tab goes out of view and subscribes again on return", () => {
    currentFlow = { id: "flow", data: { nodes: [] } };
    renderHook(() => useWebhookEvents());

    setTabVisibility("hidden");
    expect(eventSource.close).toHaveBeenCalledTimes(1);

    setTabVisibility("visible");
    expect(createEventSource).toHaveBeenCalledTimes(2);
  });
});

// A component that fails sends no end_vertex: only the run's end tells the canvas.
describe("when a run ends", () => {
  const flowBuildStatus: Record<string, { status: BuildStatus }> = {};
  const setBuildInfo = jest.fn();
  const addDataToFlowPool = jest.fn();

  beforeEach(() => {
    Object.assign(flowBuildStatus, {
      input: { status: BuildStatus.BUILT },
      model: { status: BuildStatus.BUILDING },
      output: { status: BuildStatus.TO_BUILD },
    });
    Object.assign(useFlowStore, {
      getState: () => ({
        flowBuildStatus,
        updateBuildStatus: (ids: string[], status: BuildStatus) => {
          for (const id of ids) flowBuildStatus[id] = { status };
        },
        setIsBuilding: jest.fn(),
        clearEdgesRunningByNodes: jest.fn(),
        setCurrentBuildingNodeId: jest.fn(),
        setBuildInfo,
        addDataToFlowPool,
      }),
    });
    setTabVisibility("visible");
    currentFlow = { id: "flow", data: { nodes: [] } };
    renderHook(() => useWebhookEvents());
  });

  const endRun = (data: object) =>
    act(() =>
      listenerFor("end")(
        new MessageEvent("end", { data: JSON.stringify(data) }),
      ),
    );

  it("shows the component that was still running as failed when the run fails", () => {
    endRun({ success: false, error: "401 - invalid_api_key" });

    expect(flowBuildStatus.model.status).toBe(BuildStatus.ERROR);
    expect(flowBuildStatus.input.status).toBe(BuildStatus.BUILT);
    expect(flowBuildStatus.output.status).toBe(BuildStatus.TO_BUILD);
    expect(setBuildInfo).toHaveBeenCalledWith({
      error: ["401 - invalid_api_key"],
      success: false,
    });
  });

  it("records the run's error on the failed component, which is what its status shows", () => {
    endRun({ run_id: "run", success: false, error: "401 - invalid_api_key" });

    expect(addDataToFlowPool).toHaveBeenCalledTimes(1);
    const [build, nodeId] = addDataToFlowPool.mock.calls[0];
    expect(nodeId).toBe("model");
    expect(build).toMatchObject({ id: "model", run_id: "run", valid: false });
    expect(Object.values(build.data.outputs)).toEqual([
      {
        type: "error",
        message: { errorMessage: "401 - invalid_api_key", stackTrace: "" },
      },
    ]);
  });

  it("marks no component as failed when the run succeeds", () => {
    endRun({ success: true });

    expect(addDataToFlowPool).not.toHaveBeenCalled();
    expect(
      Object.values(flowBuildStatus).map(({ status }) => status),
    ).not.toContain(BuildStatus.ERROR);
  });
});

describe("while the tab is out of view", () => {
  beforeEach(() => setTabVisibility("hidden"));

  it("keeps a Webhook flow subscribed", () => {
    currentFlow = {
      id: "flow",
      data: { nodes: [{ id: "Webhook-1", data: { type: "Webhook" } }] },
    };

    renderHook(() => useWebhookEvents());

    expect(createEventSource).toHaveBeenCalledTimes(1);
  });

  it.each<TestFlow | undefined>([
    undefined,
    { id: "flow" },
    { id: "flow", data: null },
    { id: "flow", data: {} },
    { id: "flow", data: { nodes: [] } },
  ])("does not subscribe before webhook nodes are available: %j", (flow) => {
    currentFlow = flow;

    renderHook(() => useWebhookEvents());

    expect(createEventSource).not.toHaveBeenCalled();
  });

  it.each<TestNode>([
    { id: "InboundWebhookTrigger-1", data: { type: "InboundWebhookTrigger" } },
    { id: "NotWebhook-1", data: { type: "ChatInput" } },
    { id: "Webhook-1" },
    { id: "Webhook-1", data: null },
  ])("ignores a webhook-like node ID without a Webhook type: %j", (node) => {
    currentFlow = { id: "flow", data: { nodes: [node] } };

    renderHook(() => useWebhookEvents());

    expect(createEventSource).not.toHaveBeenCalled();
  });

  it("subscribes to a Webhook component regardless of its node ID", () => {
    currentFlow = {
      id: "flow",
      data: { nodes: [{ id: "custom-id", data: { type: "Webhook" } }] },
    };

    const { unmount } = renderHook(() => useWebhookEvents());

    expect(createEventSource).toHaveBeenCalledTimes(1);
    expect(createEventSource).toHaveBeenCalledWith(
      `${BASE_URL_API}webhook-events/flow`,
      { withCredentials: true },
    );
    unmount();
    expect(eventSource.close).toHaveBeenCalledTimes(1);
  });

  it("closes the subscription when the last Webhook component is removed", () => {
    const trigger = {
      id: "InboundWebhookTrigger-1",
      data: { type: "InboundWebhookTrigger" },
    };
    currentFlow = {
      id: "flow",
      data: {
        nodes: [trigger, { id: "Webhook-1", data: { type: "Webhook" } }],
      },
    };
    const { rerender } = renderHook(() => useWebhookEvents());
    expect(createEventSource).toHaveBeenCalledTimes(1);

    currentFlow = { id: "flow", data: { nodes: [trigger] } };
    rerender();

    expect(eventSource.close).toHaveBeenCalledTimes(1);
    expect(createEventSource).toHaveBeenCalledTimes(1);
  });

  it("closes the flow subscription while the same Webhook uses its signed URL", () => {
    const flow = (value: boolean) => ({
      id: "flow",
      data: {
        nodes: [
          {
            id: "Webhook-1",
            data: {
              type: "Webhook",
              node: { template: { signed_requests: { value } } },
            },
          },
        ],
      },
    });
    currentFlow = flow(false);
    const { rerender } = renderHook(() => useWebhookEvents());
    expect(createEventSource).toHaveBeenCalledTimes(1);
    currentFlow = flow(true);
    rerender();
    expect(eventSource.close).toHaveBeenCalledTimes(1);
    expect(createEventSource).toHaveBeenCalledTimes(1);
    currentFlow = flow(false);
    rerender();
    expect(createEventSource).toHaveBeenCalledTimes(2);
  });
});
