import { act, renderHook } from "@testing-library/react";
import type { FlowEvent } from "@/types/flow-events";

const apiGetMock = jest.fn();
const applyFlowToCanvasMock = jest.fn();
const mayRepaintMock = jest.fn();
let currentFlowId = "flow-1";

jest.mock("@/hooks/flows/agent-repaint-guard", () => ({
  mayRepaintAgentChange: (...args: unknown[]) => mayRepaintMock(...args),
}));

jest.mock("@/controllers/API/api", () => ({
  api: { get: (...args: unknown[]) => apiGetMock(...args) },
}));

jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: (key: string) => `http://localhost/api/v1/${key.toLowerCase()}`,
}));

jest.mock("@/hooks/flows/use-apply-flow-to-canvas", () => ({
  __esModule: true,
  default: () => applyFlowToCanvasMock,
}));

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: { getState: () => ({ currentFlowId }) },
}));

type CanvasNode = { id: string; data: { node: { template: object } } };
let mockCanvas: { nodes: CanvasNode[]; edges: object[] } = {
  nodes: [],
  edges: [],
};
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: { getState: () => mockCanvas },
}));

import { useAgentActivityStore } from "@/stores/agentActivityStore";
import { useAgentLiveRefresh } from "../use-agent-live-refresh";

const canvasNode = (id: string): CanvasNode => ({
  id,
  data: { node: { template: {} } },
});

type Props = {
  flowId: string | undefined;
  isAgentWorking: boolean;
  events: FlowEvent[];
};

const event = (
  type: FlowEvent["type"],
  summary: string,
  timestamp = 1,
): FlowEvent => ({ type, summary, timestamp });

const flowResponse = (name: string) => ({
  data: { id: "flow-1", name, data: { nodes: [], edges: [] } },
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function mount(initial: Props) {
  return renderHook(
    ({ flowId, isAgentWorking, events }: Props) =>
      useAgentLiveRefresh(flowId, isAgentWorking, events),
    { initialProps: initial },
  );
}

describe("useAgentLiveRefresh", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    currentFlowId = "flow-1";
    apiGetMock.mockResolvedValue(flowResponse("v1"));
    mayRepaintMock.mockResolvedValue(true);
    mockCanvas = { nodes: [], edges: [] };
    useAgentActivityStore.getState().clearTouched();
  });

  it("marks the components the agent changed", async () => {
    mockCanvas = { nodes: [canvasNode("ChatInput-1")], edges: [] };
    applyFlowToCanvasMock.mockImplementationOnce(() => {
      mockCanvas = {
        nodes: [canvasNode("ChatInput-1"), canvasNode("TextInput-2")],
        edges: [],
      };
    });
    mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [event("component_added", "Added TextInput")],
    });
    await act(async () => {});

    expect(
      Object.keys(useAgentActivityStore.getState().touchedNodeIds),
    ).toEqual(["TextInput-2"]);
  });

  it("drops the marks when the person opens another flow", async () => {
    const hook = mount({ flowId: "flow-1", isAgentWorking: false, events: [] });
    useAgentActivityStore.getState().markTouched(["ChatInput-1"]);

    hook.rerender({ flowId: "flow-2", isAgentWorking: false, events: [] });

    expect(useAgentActivityStore.getState().touchedNodeIds).toEqual({});
  });

  it("leaves the canvas alone while it holds work the person has not saved", async () => {
    mayRepaintMock.mockResolvedValue(false);
    mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [event("component_configured", "Attached file a.txt")],
    });
    await act(async () => {});

    expect(mayRepaintMock).toHaveBeenCalledWith("flow-1");
    expect(apiGetMock).not.toHaveBeenCalled();
    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
  });

  it("applies the saved flow to the canvas as soon as the agent changes it", async () => {
    mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [event("component_added", "Added TextInput")],
    });
    await act(async () => {});

    expect(apiGetMock).toHaveBeenCalledWith(
      "http://localhost/api/v1/flows/flow-1",
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
    expect(applyFlowToCanvasMock).toHaveBeenCalledTimes(1);
    expect(applyFlowToCanvasMock).toHaveBeenCalledWith(
      flowResponse("v1").data,
      { fitView: false, refreshModels: false },
    );
  });

  it("zooms to fit once the agent stops adding components", async () => {
    const adds = [
      event("component_added", "Added Chat Input", 1),
      event("component_added", "Added Agent", 2),
    ];
    const hook = mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: adds.slice(0, 1),
    });
    await act(async () => {});
    hook.rerender({ flowId: "flow-1", isAgentWorking: true, events: adds });
    await act(async () => {});
    const connected = [
      ...adds,
      event("connection_added", "Connected Chat Input to Agent", 3),
    ];
    hook.rerender({
      flowId: "flow-1",
      isAgentWorking: true,
      events: connected,
    });
    await act(async () => {});
    hook.rerender({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [
        ...connected,
        event("component_configured", "Configured Agent", 4),
      ],
    });
    await act(async () => {});

    expect(
      applyFlowToCanvasMock.mock.calls.map(([, options]) => options.fitView),
    ).toEqual([false, false, true, false]);
  });

  it("applies the flow again for every later change", async () => {
    const first = [event("component_added", "Added TextInput", 1)];
    const hook = mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: first,
    });
    await act(async () => {});

    apiGetMock.mockResolvedValue(flowResponse("v2"));
    hook.rerender({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [...first, event("connection_added", "Connected A to B", 2)],
    });
    await act(async () => {});

    expect(applyFlowToCanvasMock).toHaveBeenCalledTimes(2);
    // The connection ends the adding, so this repaint also frames the canvas.
    expect(applyFlowToCanvasMock).toHaveBeenLastCalledWith(
      flowResponse("v2").data,
      { fitView: true, refreshModels: false },
    );
  });

  it("leaves the canvas alone while no agent is working", async () => {
    mount({
      flowId: "flow-1",
      isAgentWorking: false,
      events: [event("component_added", "Added TextInput")],
    });
    await act(async () => {});

    expect(apiGetMock).not.toHaveBeenCalled();
    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
  });

  it("does not fetch for a done signal, which changes nothing on the canvas", async () => {
    const first = [event("component_added", "Added TextInput", 1)];
    const hook = mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: first,
    });
    await act(async () => {});

    hook.rerender({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [...first, event("flow_settled", "Done", 2)],
    });
    await act(async () => {});

    expect(apiGetMock).toHaveBeenCalledTimes(1);
  });

  it("drops an older response that arrives after a newer change", async () => {
    const slow = deferred<ReturnType<typeof flowResponse>>();
    apiGetMock.mockReturnValueOnce(slow.promise);
    const first = [event("component_added", "Added TextInput", 1)];
    const hook = mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: first,
    });
    await act(async () => {});

    apiGetMock.mockResolvedValueOnce(flowResponse("v2"));
    hook.rerender({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [...first, event("component_added", "Added Prompt", 2)],
    });
    await act(async () => {});
    await act(async () => {
      slow.resolve(flowResponse("v1"));
    });

    expect(applyFlowToCanvasMock).toHaveBeenCalledTimes(1);
    expect(applyFlowToCanvasMock).toHaveBeenCalledWith(
      flowResponse("v2").data,
      { fitView: false, refreshModels: false },
    );
  });

  it("drops a response that arrives after the agent is done", async () => {
    const slow = deferred<ReturnType<typeof flowResponse>>();
    apiGetMock.mockReturnValueOnce(slow.promise);
    const events = [event("component_added", "Added TextInput")];
    const hook = mount({ flowId: "flow-1", isAgentWorking: true, events });
    await act(async () => {});

    hook.rerender({ flowId: "flow-1", isAgentWorking: false, events });
    await act(async () => {
      slow.resolve(flowResponse("v1"));
    });

    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
  });

  it("does not paint a flow the person has already left", async () => {
    const slow = deferred<ReturnType<typeof flowResponse>>();
    apiGetMock.mockReturnValueOnce(slow.promise);
    mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [event("component_added", "Added TextInput")],
    });
    await act(async () => {});

    currentFlowId = "flow-2";
    await act(async () => {
      slow.resolve(flowResponse("v1"));
    });

    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
  });

  it("keeps going when one refresh fails, so the next change still shows", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    apiGetMock.mockRejectedValueOnce(new Error("network down"));
    const first = [event("component_added", "Added TextInput", 1)];
    const hook = mount({
      flowId: "flow-1",
      isAgentWorking: true,
      events: first,
    });
    await act(async () => {});

    hook.rerender({
      flowId: "flow-1",
      isAgentWorking: true,
      events: [...first, event("component_added", "Added Prompt", 2)],
    });
    await act(async () => {});

    expect(applyFlowToCanvasMock).toHaveBeenCalledTimes(1);
    warn.mockRestore();
  });
});
