import { act, renderHook } from "@testing-library/react";
import { ReadableStream } from "stream/web";
import { queryClient } from "@/contexts";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useMessagesStore } from "@/stores/messagesStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { useUtilityStore } from "@/stores/utilityStore";
import type { AllNodeType } from "@/types/flow";
import { useIOSendMessage } from "../use-io-send-message";

const chatInput: AllNodeType = {
  id: "ChatInput-1",
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: {
    id: "ChatInput-1",
    type: "ChatInput",
    node: {
      display_name: "Chat Input",
      template: {},
      description: "",
      documentation: "",
    },
  },
};

function sse(events: object[]) {
  return {
    ok: true,
    status: 200,
    headers: { get: () => "text/event-stream" },
    body: new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(
            events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""),
          ),
        );
        controller.close();
      },
    }),
  };
}

const userMessageEvent = {
  type: "CUSTOM",
  name: "langflow.event",
  value: {
    event_type: "add_message",
    data: {
      id: "message-1",
      flow_id: "flow-1",
      session_id: "session-1",
      text: "Hello",
      sender: "User",
      sender_name: "User",
      timestamp: new Date().toISOString(),
      files: [],
    },
  },
};

const SHARED_HINT =
  "This shared playground can't use the flow owner's credentials or knowledge bases. If the flow needs them, ask its owner.";

beforeEach(() => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  queryClient.clear();
  useFlowsManagerStore.setState({
    currentFlowId: "flow-1",
    currentFlow: {
      id: "flow-1",
      name: "Test flow",
      description: "",
      data: {
        nodes: [chatInput],
        edges: [],
        viewport: { x: 0, y: 0, zoom: 1 },
      },
    },
  });
  useFlowStore.setState({
    nodes: [chatInput],
    edges: [],
    playgroundPage: true,
    isBuilding: false,
    buildInfo: null,
    flowBuildStatus: {},
  });
  useAlertStore.setState({
    errorData: { title: "", list: [] },
    notificationList: [],
    tempNotificationList: [],
  });
  useMessagesStore.setState({ messages: [] });
  useUtilityStore.setState({ chatValueStore: "Hello" });
  usePlaygroundStore.setState({ runError: null });
});

afterEach(() => {
  jest.restoreAllMocks();
});

async function send() {
  const { result } = renderHook(() =>
    useIOSendMessage({ sessionId: "session-1", chatInputId: "ChatInput-1" }),
  );
  await act(async () => {
    await result.current({ repeat: 1 });
  });
}

it("keeps a shared-playground run error in the chat after the server accepted the message", async () => {
  global.fetch = jest
    .fn()
    .mockResolvedValue(
      sse([
        { type: "RUN_STARTED", threadId: "session-1", runId: "run-1" },
        userMessageEvent,
        { type: "RUN_ERROR", message: "Workflow execution failed." },
      ]),
    );

  await send();

  expect(usePlaygroundStore.getState().runError?.message).toBe(
    `Workflow execution failed.\n${SHARED_HINT}`,
  );
  // The message went through, so the draft is not handed back.
  expect(useUtilityStore.getState().chatValueStore).toBe("");
});

it("maps a coded refusal and gives the draft back", async () => {
  global.fetch = jest.fn().mockResolvedValue({
    ok: false,
    status: 429,
    headers: { get: () => "application/json" },
    text: async () =>
      JSON.stringify({
        detail: {
          error: "Too many requests",
          code: "RATE_LIMITED",
          message: "Too many public workflow runs from this client.",
        },
      }),
  });

  const { result } = renderHook(() =>
    useIOSendMessage({ sessionId: "session-1", chatInputId: "ChatInput-1" }),
  );
  // Rejecting lets ChatInput give back the attachments it cleared, not only the text.
  await act(async () => {
    await expect(result.current({ repeat: 1 })).rejects.toThrow(
      "Too many runs in a short time.",
    );
  });

  expect(usePlaygroundStore.getState().runError?.message).toBe(
    "Too many runs in a short time. Wait a minute, then send your message again.",
  );
  expect(useUtilityStore.getState().chatValueStore).toBe("Hello");
});

it("does not show an unrelated alert raised while the run was pending", async () => {
  global.fetch = jest.fn().mockImplementation(async () => {
    useAlertStore
      .getState()
      .setErrorData({ title: "Could not delete the session" });
    // The stream closes without RUN_FINISHED or RUN_ERROR.
    return sse([
      { type: "RUN_STARTED", threadId: "session-1", runId: "run-1" },
    ]);
  });
  const { result } = renderHook(() =>
    useIOSendMessage({ sessionId: "session-1", chatInputId: "ChatInput-1" }),
  );

  await act(async () => {
    await expect(result.current({ repeat: 1 })).rejects.toBeDefined();
  });

  expect(usePlaygroundStore.getState().runError?.message).toBe(
    "Workflow run ended unexpectedly",
  );
});

it("does not report an earlier run's failure when buildFlow returns without running", async () => {
  const realBuildFlow = useFlowStore.getState().buildFlow;
  // As the editor's conflict guard does: return before buildInfo is reset.
  const buildFlow = jest.fn().mockResolvedValue(undefined);
  useFlowStore.setState({
    buildFlow,
    buildInfo: { success: false, error: ["Earlier failure"] },
  });

  try {
    await send();
  } finally {
    useFlowStore.setState({ buildFlow: realBuildFlow });
  }

  expect(buildFlow).toHaveBeenCalledTimes(1);
  expect(usePlaygroundStore.getState().runError).toBeNull();
});

it("clears the previous error when the user sends again and the run succeeds", async () => {
  usePlaygroundStore.setState({
    runError: { flowId: "flow-1", message: "Workflow execution failed." },
  });
  global.fetch = jest
    .fn()
    .mockResolvedValue(
      sse([
        { type: "RUN_STARTED", threadId: "session-1", runId: "run-1" },
        userMessageEvent,
        { type: "RUN_FINISHED", threadId: "session-1", runId: "run-1" },
      ]),
    );

  await send();

  expect(usePlaygroundStore.getState().runError).toBeNull();
});

it("does not send while a run is in progress", async () => {
  useFlowStore.setState({ isBuilding: true });
  usePlaygroundStore.setState({
    runError: { flowId: "flow-1", message: "Earlier error." },
  });
  global.fetch = jest.fn();

  await send();

  expect(global.fetch).not.toHaveBeenCalled();
  expect(usePlaygroundStore.getState().runError?.message).toBe(
    "Earlier error.",
  );
});

describe("when buildFlow throws", () => {
  const realBuildFlow = useFlowStore.getState().buildFlow;
  afterEach(() => useFlowStore.setState({ buildFlow: realBuildFlow }));

  async function sendRejected() {
    const { result } = renderHook(() =>
      useIOSendMessage({ sessionId: "session-1", chatInputId: "ChatInput-1" }),
    );
    await act(async () => {
      await expect(result.current({ repeat: 1 })).rejects.toBeDefined();
    });
  }

  it("shows the generic notice when nothing raised an alert", async () => {
    useFlowStore.setState({
      buildFlow: jest.fn().mockRejectedValue({ message: '{"detail":"raw"}' }),
    });

    await sendRejected();

    expect(usePlaygroundStore.getState().runError).toEqual({
      flowId: "flow-1",
      message: "The run failed. Try again.",
    });
  });

  it("shows a plain error message as is", async () => {
    useFlowStore.setState({
      buildFlow: jest.fn().mockRejectedValue(new Error("boom")),
    });

    await sendRejected();

    expect(usePlaygroundStore.getState().runError?.message).toBe("boom");
  });

  it("clears the notice when the next send succeeds", async () => {
    const buildFlow = jest
      .fn()
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce(undefined);
    useFlowStore.setState({ buildFlow });

    await sendRejected();
    expect(usePlaygroundStore.getState().runError?.message).toBe("boom");
    await send();

    expect(buildFlow).toHaveBeenCalledTimes(2);
    expect(usePlaygroundStore.getState().runError).toBeNull();
  });
});
