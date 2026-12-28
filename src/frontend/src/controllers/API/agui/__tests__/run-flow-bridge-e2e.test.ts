/**
 * End-to-end tests for the AG-UI bridge: drive `runFlowAGUI` against a
 * synthetic SSE stream and assert side effects on the real `flowStore` +
 * `alertStore` singletons. The unit tests in `run-flow-bridge.test.ts`
 * only cover the event-dispatch return-value contract, so this file
 * pins the integration: a realistic event sequence has to leave the
 * canvas in the expected resolved state (or surface the error to the
 * alert store on RUN_ERROR).
 */

import { waitFor } from "@testing-library/react";
import { BuildStatus } from "@/constants/enums";
import { queryClient } from "@/contexts";
import {
  createRunJsonPreviews,
  useJsonPreviews,
} from "@/controllers/API/agui/json-previews";
import { runFlowAGUI } from "@/controllers/API/agui/run-flow-bridge";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import { useMessagesStore } from "@/stores/messagesStore";
import type { Message } from "@/types/messages";

beforeAll(() => {
  // jsdom lacks the codecs the AG-UI SSE decoder uses; pull them from
  // node's `util` exactly as `run-agent.test.ts` does.
  const g = global as {
    fetch?: unknown;
    TextEncoder?: unknown;
    TextDecoder?: unknown;
  };
  const util = require("util") as {
    TextEncoder: typeof TextEncoder;
    TextDecoder: typeof TextDecoder;
  };
  if (typeof g.TextEncoder !== "function") g.TextEncoder = util.TextEncoder;
  if (typeof g.TextDecoder !== "function") g.TextDecoder = util.TextDecoder;
  if (typeof g.fetch !== "function") {
    g.fetch = () => Promise.reject(new Error("fetch not stubbed"));
  }
});

beforeEach(() => {
  queryClient.clear();
  // Reset only the slices the bridge writes to. Touching the full state
  // would clobber action implementations (Zustand stores actions in the
  // same state object).
  useFlowStore.setState({
    flowBuildStatus: {},
    flowPool: {},
    isBuilding: true,
    buildInfo: null,
    buildDuration: null,
  });
  useAlertStore.setState({
    errorData: { title: "", list: [] },
    noticeData: { title: "", list: [] },
    notificationList: [],
    tempNotificationList: [],
  });
  // The CUSTOM(langflow.event, add_message) branch routes through
  // ``handleMessageEvent``, which appends to ``useMessagesStore``. Clearing
  // here keeps the assertion below honest across reruns.
  useMessagesStore.setState({ messages: [] });
});

// Minimal fake Response sufficient for `runHttpRequest`'s SSE decoder.
// Lifted from the pattern in `run-agent.test.ts` so the bridge sees
// exactly what the wire produces.
function sseResponse(events: object[], { keepOpen = false } = {}): unknown {
  const encoder = new (
    globalThis as { TextEncoder: typeof TextEncoder }
  ).TextEncoder();
  const payload = encoder.encode(
    events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""),
  );
  let delivered = false;
  return {
    ok: true,
    status: 200,
    headers: {
      get(key: string) {
        return key.toLowerCase() === "content-type"
          ? "text/event-stream"
          : null;
      },
    },
    body: {
      getReader() {
        return {
          async read() {
            if (delivered && keepOpen) return new Promise(() => {});
            if (delivered) return { done: true, value: undefined };
            delivered = true;
            return { done: false, value: payload };
          },
          async cancel() {
            /* no-op */
          },
        };
      },
    },
    text: async () => "",
  };
}

const messageEvent = (eventType: string, data: object) => ({
  type: "CUSTOM",
  name: "langflow.event",
  value: { event_type: eventType, data: { id: "msg-1", ...data } },
});

const partialMessage = messageEvent("add_message", {
  flow_id: "flow-1",
  session_id: "thread-1",
  sender: "Machine",
  text: "",
  properties: { state: "partial" },
});

describe("run-scoped JSON previews", () => {
  it.each(["add_message", "error", "remove_message"])(
    "releases the snapshot on terminal %s without waiting for the run to finish",
    (event) => {
      const run = createRunJsonPreviews();
      run.update("token", { id: "msg-1", json_preview: "[1]" });
      expect(useJsonPreviews.getState().has("msg-1")).toBe(true);
      run.update(event, { id: "msg-1", properties: { state: "complete" } });
      expect(useJsonPreviews.getState().has("msg-1")).toBe(false);
    },
  );

  it("does not clear a newer run's preview for the same message", () => {
    const first = createRunJsonPreviews();
    const second = createRunJsonPreviews();
    first.update("token", { id: "msg-1", json_preview: "[1]" });
    second.update("token", { id: "msg-1", json_preview: "[2]" });
    first.clear();
    expect(useJsonPreviews.getState().get("msg-1")?.text).toBe("[2]");
    second.clear();
  });
});

describe("runFlowAGUI end-to-end", () => {
  it("clears the current JSON preview when a stream is aborted", async () => {
    const controller = new AbortController();
    const response = sseResponse(
      [
        { type: "RUN_STARTED", threadId: "thread-1", runId: "run-1" },
        partialMessage,
        messageEvent("token", { chunk: "[1", json_preview: "[1]" }),
      ],
      { keepOpen: true },
    );
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(response as Response);
    try {
      const run = runFlowAGUI({
        flowId: "flow-1",
        message: "hi",
        signal: controller.signal,
      });
      await waitFor(() => {
        expect(useJsonPreviews.getState().get("msg-1")?.text).toBe("[1]");
      });
      controller.abort();
      await run;
      expect(useJsonPreviews.getState().has("msg-1")).toBe(false);
    } finally {
      controller.abort();
      fetchSpy.mockRestore();
    }
  });

  it("keeps previews out of both message caches and clears only the finished run", async () => {
    const queryKey = [
      "useGetMessagesQuery",
      { id: "flow-1", session_id: "thread-1" },
    ];
    queryClient.setQueryData(queryKey, []);
    const other = createRunJsonPreviews();
    other.update("token", { id: "other", json_preview: "[0]" });
    const updates: (string | undefined)[] = [];
    const unsubscribe = useJsonPreviews.subscribe((previews) => {
      updates.push(previews.get("msg-1")?.text);
    });
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(
        sseResponse([
          { type: "RUN_STARTED", threadId: "thread-1", runId: "run-1" },
          partialMessage,
          messageEvent("token", { chunk: "[1", json_preview: "[1]" }),
          messageEvent("token", { chunk: "," }),
          messageEvent("token", { chunk: "2", json_preview: "[1, 2]" }),
          { type: "RUN_FINISHED", threadId: "thread-1", runId: "run-1" },
        ]) as Response,
      );
    try {
      await runFlowAGUI({ flowId: "flow-1", message: "hi" });

      expect(updates).toEqual(["[1]", "[1, 2]", undefined]);
      expect(useJsonPreviews.getState().get("other")?.text).toBe("[0]");
      for (const message of [
        queryClient.getQueryData<Message[]>(queryKey)?.[0],
        useMessagesStore.getState().messages[0],
      ]) {
        expect(message).toMatchObject({ id: "msg-1", text: "[1,2" });
        expect(message).not.toHaveProperty("json_preview");
      }
    } finally {
      fetchSpy.mockRestore();
      unsubscribe();
      other.clear();
    }
  });

  it("keeps a substitution notice visible when the workflow succeeds", async () => {
    const message =
      "Custom components are disabled (LANGFLOW_ALLOW_CUSTOM_COMPONENTS=false). This run uses the server's Agent code. The saved flow is unchanged.";
    const events = [
      { type: "RUN_STARTED", threadId: "thread-1", runId: "run-1" },
      { type: "CUSTOM", name: "langflow.warning", value: { message } },
      { type: "RUN_FINISHED", threadId: "thread-1", runId: "run-1" },
    ];
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(sseResponse(events) as Response);
    try {
      await runFlowAGUI({ flowId: "flow-1", threadId: "thread-1" });
      expect(useFlowStore.getState().buildInfo).toEqual({ success: true });
      expect(useFlowStore.getState().isBuilding).toBe(false);
      const alerts = useAlertStore.getState();
      expect(alerts.errorData.title).toBe("");
      expect(alerts.noticeData).toEqual({
        title: "Workflow warning",
        list: [message],
      });
      expect(alerts.notificationList).toEqual(
        expect.arrayContaining([
          expect.objectContaining({ type: "notice", list: [message] }),
        ]),
      );
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("folds a full RUN_STARTED → STATE_DELTA → RUN_FINISHED stream into flowStore", async () => {
    const events = [
      {
        type: "RUN_STARTED",
        threadId: "thread-1",
        runId: "run-1",
        timestamp: 0,
      },
      {
        type: "STATE_SNAPSHOT",
        snapshot: { nodes: {} },
        timestamp: 0,
      },
      {
        type: "STATE_DELTA",
        delta: [
          {
            op: "add",
            path: "/nodes/node-a",
            value: { status: "running", output: null },
          },
        ],
        timestamp: 0,
      },
      {
        type: "STATE_DELTA",
        delta: [
          {
            op: "replace",
            path: "/nodes/node-a",
            value: {
              status: "success",
              output: { results: { text: "hello" } },
            },
          },
        ],
        timestamp: 0,
      },
      {
        type: "CUSTOM",
        name: "langflow.event",
        value: {
          event_type: "add_message",
          data: {
            id: "msg-1",
            text: "hello from agent",
            sender: "AI",
            sender_name: "agent",
            session_id: "thread-1",
          },
        },
        timestamp: 0,
        rawEvent: {},
      },
      {
        type: "RUN_FINISHED",
        threadId: "thread-1",
        runId: "run-1",
        timestamp: 0,
      },
    ];

    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse(events)) as unknown as typeof fetch);

    try {
      await runFlowAGUI({
        flowId: "flow-1",
        message: "hi",
        threadId: "thread-1",
      });

      const flow = useFlowStore.getState();
      expect(flow.isBuilding).toBe(false);
      expect(flow.buildInfo).toEqual({ success: true });
      // Final delta carries a real output, so the flow pool gets the entry
      // stamped with the runId server announced via RUN_STARTED.
      expect(flow.flowPool["node-a"]).toHaveLength(1);
      expect(flow.flowPool["node-a"][0]).toMatchObject({
        id: "node-a",
        run_id: "run-1",
        valid: true,
      });
      // `revertBuiltStatusFromBuilding` is called after the run, but the
      // final status here came in as `success` already so it stays BUILT.
      expect(flow.flowBuildStatus["node-a"]?.status).toBe(BuildStatus.BUILT);
      // The CUSTOM(langflow.event) frame was routed through
      // ``handleMessageEvent``, which appended to ``useMessagesStore``.
      // Pinning the side effect proves the bridge dispatch actually wires
      // a realistic ``event_type`` through to the chat-view handler, not
      // just an inert pass-through.
      const messages = useMessagesStore.getState().messages;
      expect(messages).toHaveLength(1);
      expect(messages[0]).toMatchObject({ id: "msg-1", sender: "AI" });
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it.each([
    { message: "graph blew up", code: undefined },
    {
      message:
        "The provider credential is expired or was rejected.\n\nReconnect the integration and try again.",
      code: "auth-expired",
    },
  ])(
    "surfaces RUN_ERROR details to alertStore and clears isBuilding: $code",
    async ({ message, code }) => {
      const displayed = code ? `[${code}] ${message}` : message;
      const events = [
        {
          type: "RUN_STARTED",
          threadId: "thread-1",
          runId: "run-1",
          timestamp: 0,
        },
        {
          type: "RUN_ERROR",
          message,
          code,
          timestamp: 0,
        },
      ];

      const fetchSpy = jest
        .spyOn(global as { fetch: typeof fetch }, "fetch")
        .mockImplementation((async () =>
          sseResponse(events)) as unknown as typeof fetch);

      try {
        await runFlowAGUI({ flowId: "flow-1", message: "boom" });

        const flow = useFlowStore.getState();
        const alert = useAlertStore.getState();
        expect(flow.isBuilding).toBe(false);
        expect(flow.buildInfo).toEqual({
          error: [displayed],
          success: false,
        });
        expect(alert.errorData.title).toBe("Workflow run failed");
        expect(alert.errorData.list).toEqual([displayed]);
      } finally {
        fetchSpy.mockRestore();
      }
    },
  );

  it("adds the shared-playground hint only for a run on the public endpoint", async () => {
    const events = [
      { type: "RUN_STARTED", threadId: "thread-1", runId: "run-1" },
      { type: "RUN_ERROR", message: "boom" },
    ];
    useFlowStore.setState({ playgroundPage: true });
    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse(events)) as unknown as typeof fetch);

    try {
      await runFlowAGUI({
        flowId: "flow-1",
        message: "hello",
        usePublicEndpoint: false,
      });

      expect(useAlertStore.getState().errorData.list).toEqual(["boom"]);
    } finally {
      fetchSpy.mockRestore();
      useFlowStore.setState({ playgroundPage: false });
    }
  });

  it("tells a shared-playground visitor why a run can fail there", async () => {
    const events = [
      { type: "RUN_STARTED", threadId: "thread-1", runId: "run-1" },
      { type: "RUN_ERROR", message: "Workflow execution failed." },
    ];
    useFlowStore.setState({ playgroundPage: true });
    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse(events)) as unknown as typeof fetch);

    try {
      await runFlowAGUI({ flowId: "flow-1", message: "hello" });

      expect(useAlertStore.getState().errorData.list).toEqual([
        "Workflow execution failed.",
        "This shared playground can't use the flow owner's credentials or knowledge bases. If the flow needs them, ask its owner.",
      ]);
    } finally {
      fetchSpy.mockRestore();
      useFlowStore.setState({ playgroundPage: false });
    }
  });

  it("shows the maintenance refusal without the HTTP or JSON wrapper", async () => {
    const detail = "This instance is in maintenance mode.";
    const fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 503,
      headers: new Headers({ "content-type": "application/json" }),
      text: async () => JSON.stringify({ detail }),
    } as Response);

    try {
      await runFlowAGUI({ flowId: "flow-1", message: "hello" });
      expect(useFlowStore.getState().buildInfo).toEqual({
        error: [detail],
        success: false,
      });
      expect(useAlertStore.getState().errorData.list).toEqual([detail]);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("marks still-running nodes as ERROR when a run-level RUN_ERROR arrives", async () => {
    const events = [
      {
        type: "RUN_STARTED",
        threadId: "thread-1",
        runId: "run-1",
        timestamp: 0,
      },
      {
        type: "STATE_DELTA",
        delta: [
          {
            op: "add",
            path: "/nodes/node-a",
            value: { status: "running", output: null },
          },
        ],
        timestamp: 0,
      },
      {
        type: "RUN_ERROR",
        message: "graph blew up",
        timestamp: 0,
      },
    ];
    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse(events)) as unknown as typeof fetch);

    try {
      await runFlowAGUI({ flowId: "flow-1", message: "boom" });

      const flow = useFlowStore.getState();
      expect(flow.flowBuildStatus["node-a"]?.status).toBe(BuildStatus.ERROR);
      expect(flow.buildInfo).toEqual({
        error: ["graph blew up"],
        success: false,
      });
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("does not write success buildInfo for silent runs", async () => {
    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse([
          {
            type: "RUN_STARTED",
            threadId: "thread-1",
            runId: "run-1",
            timestamp: 0,
          },
          {
            type: "RUN_FINISHED",
            threadId: "thread-1",
            runId: "run-1",
            timestamp: 0,
          },
        ])) as unknown as typeof fetch);

    try {
      await runFlowAGUI({ flowId: "flow-1", message: "hi", silent: true });

      const flow = useFlowStore.getState();
      expect(flow.isBuilding).toBe(false);
      expect(flow.buildInfo).toBeNull();
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("preserves build_duration from the legacy end side-channel", async () => {
    const queryKey = [
      "useGetMessagesQuery",
      { id: "flow-1", session_id: "thread-1" },
    ];
    const botMessage: Message = {
      id: "msg-duration",
      flow_id: "flow-1",
      session_id: "thread-1",
      sender: "Machine",
      sender_name: "agent",
      text: "hello",
      timestamp: "2026-06-10T12:00:00.000Z",
      files: [],
      edit: false,
      background_color: "",
      text_color: "",
      properties: {},
    };
    queryClient.setQueryData(queryKey, [botMessage]);
    useMessagesStore.setState({ messages: [botMessage] });
    useFlowStore.setState({
      buildingFlowId: "flow-1",
      buildingSessionId: "thread-1",
    });

    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse([
          {
            type: "CUSTOM",
            name: "langflow.event",
            value: { event_type: "end", data: { build_duration: 1.5 } },
            timestamp: 0,
            rawEvent: {},
          },
          {
            type: "RUN_FINISHED",
            threadId: "thread-1",
            runId: "run-1",
            timestamp: 0,
          },
        ])) as unknown as typeof fetch);

    try {
      await runFlowAGUI({ flowId: "flow-1", message: "hi" });

      expect(useFlowStore.getState().buildDuration).toBe(1500);
      expect(
        queryClient.getQueryData<Message[]>(queryKey)?.[0].properties
          ?.build_duration,
      ).toBe(1500);
      expect(
        useMessagesStore.getState().messages[0].properties?.build_duration,
      ).toBe(1500);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("does not overwrite an existing message build_duration", async () => {
    const queryKey = [
      "useGetMessagesQuery",
      { id: "flow-1", session_id: "thread-1" },
    ];
    const botMessage: Message = {
      id: "msg-duration",
      flow_id: "flow-1",
      session_id: "thread-1",
      sender: "Machine",
      sender_name: "agent",
      text: "hello",
      timestamp: "2026-06-10T12:00:00.000Z",
      files: [],
      edit: false,
      background_color: "",
      text_color: "",
      properties: { build_duration: 500 },
    };
    queryClient.setQueryData(queryKey, [botMessage]);
    useMessagesStore.setState({ messages: [botMessage] });
    useFlowStore.setState({
      buildingFlowId: "flow-1",
      buildingSessionId: "thread-1",
    });

    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse([
          {
            type: "CUSTOM",
            name: "langflow.event",
            value: { event_type: "end", data: { build_duration: 1.5 } },
            timestamp: 0,
            rawEvent: {},
          },
          {
            type: "RUN_FINISHED",
            threadId: "thread-1",
            runId: "run-1",
            timestamp: 0,
          },
        ])) as unknown as typeof fetch);

    try {
      await runFlowAGUI({ flowId: "flow-1", message: "hi" });

      expect(useFlowStore.getState().buildDuration).toBe(1500);
      expect(
        queryClient.getQueryData<Message[]>(queryKey)?.[0].properties
          ?.build_duration,
      ).toBe(500);
      expect(
        useMessagesStore.getState().messages[0].properties?.build_duration,
      ).toBe(500);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("appends component log events to the flow pool", async () => {
    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse([
          {
            type: "CUSTOM",
            name: "langflow.log",
            value: {
              component_id: "node-a",
              output: "debug",
              name: "Debug",
              message: "hello",
              type: "info",
            },
            timestamp: 0,
            rawEvent: {},
          },
          {
            type: "RUN_FINISHED",
            threadId: "thread-1",
            runId: "run-1",
            timestamp: 0,
          },
        ])) as unknown as typeof fetch);

    try {
      await runFlowAGUI({ flowId: "flow-1", message: "hi" });

      const entry = useFlowStore.getState().flowPool["node-a"]?.[0];
      expect(entry?.data.logs?.debug).toEqual([
        { name: "Debug", message: "hello", type: "info" },
      ]);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("records a failure when the stream closes without RUN_FINISHED or RUN_ERROR", async () => {
    /**
     * Server-side crash, truncated proxy response, or a buggy stream can
     * close the SSE without delivering a terminal event. ``buildInfo`` must
     * surface that as an error so the caller's analytics doesn't record a
     * silent close as success.
     */
    const events = [
      {
        type: "RUN_STARTED",
        threadId: "thread-1",
        runId: "run-1",
        timestamp: 0,
      },
      // No RUN_FINISHED or RUN_ERROR.
    ];
    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation((async () =>
        sseResponse(events)) as unknown as typeof fetch);

    try {
      await runFlowAGUI({ flowId: "flow-1", message: "silent" });

      const flow = useFlowStore.getState();
      expect(flow.isBuilding).toBe(false);
      expect(flow.buildInfo).toEqual({
        error: ["Workflow run ended unexpectedly"],
        success: false,
      });
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("aborts the in-flight SSE when the caller's AbortSignal fires", async () => {
    /**
     * ``flowStore.stopBuilding`` aborts its build controller. The signal is
     * passed to ``runFlowAGUI`` so the underlying fetch is cancelled too;
     * without the plumbing, Stop would update local state but the SSE
     * stream would keep running on the wire.
     */
    const signals: AbortSignal[] = [];
    const encoder = new (
      globalThis as { TextEncoder: typeof TextEncoder }
    ).TextEncoder();
    const payload = encoder.encode(
      [
        {
          type: "RUN_STARTED",
          threadId: "thread-1",
          runId: "run-1",
          timestamp: 0,
        },
        {
          type: "STATE_DELTA",
          delta: [
            {
              op: "add",
              path: "/nodes/node-a",
              value: { status: "running", output: null },
            },
            {
              op: "add",
              path: "/nodes/node-b",
              value: { status: "running", output: null },
            },
            {
              op: "replace",
              path: "/nodes/node-b",
              value: {
                status: "success",
                output: { results: { text: "done" } },
              },
            },
          ],
          timestamp: 0,
        },
      ]
        .map((event) => `data: ${JSON.stringify(event)}\n\n`)
        .join(""),
    );
    const fetchSpy = jest
      .spyOn(global as { fetch: typeof fetch }, "fetch")
      .mockImplementation(((_input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.signal) signals.push(init.signal);
        let delivered = false;
        return Promise.resolve({
          ok: true,
          status: 200,
          headers: {
            get(key: string) {
              return key.toLowerCase() === "content-type"
                ? "text/event-stream"
                : null;
            },
          },
          body: {
            getReader() {
              return {
                read: () => {
                  if (!delivered) {
                    delivered = true;
                    return Promise.resolve({ done: false, value: payload });
                  }
                  return new Promise(() => {});
                },
                cancel: async () => {},
              };
            },
          },
          text: async () => "",
        } as unknown as Response);
      }) as unknown as typeof fetch);

    try {
      useFlowStore.setState({
        flowBuildStatus: {
          "node-a": { status: BuildStatus.TO_BUILD },
          "node-b": { status: BuildStatus.TO_BUILD },
        },
      });

      const controller = new AbortController();
      const runPromise = runFlowAGUI({
        flowId: "flow-1",
        message: "stop-me",
        signal: controller.signal,
      });
      // Yield so fetch + subscribe wire up.
      await Promise.resolve();
      await Promise.resolve();

      expect(signals.length).toBe(1);
      expect(signals[0].aborted).toBe(false);

      controller.abort();
      await runPromise;

      expect(signals[0].aborted).toBe(true);
      const flow = useFlowStore.getState();
      expect(flow.isBuilding).toBe(false);
      expect(flow.flowBuildStatus["node-a"]?.status).toBe(BuildStatus.TO_BUILD);
      expect(flow.flowBuildStatus["node-b"]?.status).toBe(BuildStatus.BUILT);
      // ``buildInfo`` is recorded as a failure (so trackFlowBuild sees the
      // cancellation as an error) but without an ``error`` string: the
      // caller's stopBuilding already shows the user-facing "Build stopped"
      // alert and a duplicate inside the canvas footer would trip locators.
      expect(flow.buildInfo).toEqual({ success: false });
    } finally {
      fetchSpy.mockRestore();
    }
  });
});
