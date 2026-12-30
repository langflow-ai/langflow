import { useVoiceControlStore } from "@/stores/voiceControlStore";
import type { LiveCommand, LiveEvent } from "../live-events";
import type { ToolRunner } from "../tool-runner";
import { AWAY_AFTER_MS, SLEEP_AFTER_MS, VoiceSession } from "../voice-session";

type Handlers = {
  onEvent: (event: LiveEvent) => void;
  onSpeaking: (speaking: boolean) => void;
  onLost: () => void;
};

let provider: Handlers;
let sent: LiveCommand[];
const close = jest.fn();
let openFlow: string | null = null;

jest.mock("../flow-canvas", () => ({ openFlowId: () => openFlow }));

jest.mock("../live-connection", () => ({
  LiveConnection: class {
    constructor(_microphone: unknown, handlers: Handlers) {
      provider = handlers;
    }
    open = () => Promise.resolve();
    send = (command: LiveCommand) => sent.push(command);
    setInput = jest.fn();
    close = close;
  },
}));

const state = () => useVoiceControlStore.getState();
const event = (type: string, extra: object = {}) =>
  provider.onEvent({
    type: "response.event",
    delegation_id: "d1",
    event: { type, ...extra },
  } as unknown as LiveEvent);
const call = (name: string, id = "c1", args = "{}") =>
  event("response.output_item.done", {
    item: { type: "function_call", call_id: id, name, arguments: args },
  });
const flush = () => jest.advanceTimersByTimeAsync(0);

describe("VoiceSession", () => {
  const run = jest.fn();
  const answerReview = jest.fn();
  const runner = {
    run,
    answerReview,
    dropReview: jest.fn(),
    waitsForRun: false,
    personTookOver: false,
  };
  let session: VoiceSession;

  beforeEach(async () => {
    jest.useFakeTimers();
    jest.clearAllMocks();
    sent = [];
    runner.waitsForRun = false;
    run.mockResolvedValue({ ok: true });
    answerReview.mockResolvedValue({ clicked: true });
    state().reset();
    state().patch({ history: [] });
    session = new VoiceSession(runner as unknown as ToolRunner, jest.fn());
    await session.start({} as MediaStream, async () => "");
  });

  afterEach(() => {
    session.end();
    jest.useRealTimers();
  });

  it("sleeps after five silent seconds and closes the paid session", async () => {
    await jest.advanceTimersByTimeAsync(SLEEP_AFTER_MS - 500);
    expect(state().status).toBe("live");
    await jest.advanceTimersByTimeAsync(1000);
    expect(state().status).toBe("idle");
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("stays awake while either side speaks", async () => {
    provider.onSpeaking(true);
    await jest.advanceTimersByTimeAsync(20_000);
    expect(state().status).toBe("live");
    provider.onSpeaking(false);
    await jest.advanceTimersByTimeAsync(4000);
    expect(state().status).toBe("live");
    await jest.advanceTimersByTimeAsync(2000);
    expect(state().status).toBe("idle");
  });

  it("gives five seconds to answer after long work", async () => {
    event("response.created");
    await jest.advanceTimersByTimeAsync(30_000);
    expect(state().status).toBe("live");
    event("response.completed");
    await jest.advanceTimersByTimeAsync(4000);
    expect(state().status).toBe("live");
    await jest.advanceTimersByTimeAsync(2000);
    expect(state().status).toBe("idle");
  });

  it("ends a review or a stuck answer that nobody comes back to", async () => {
    event("response.created");
    await jest.advanceTimersByTimeAsync(AWAY_AFTER_MS + 1000);
    expect(state().status).toBe("idle");
  });

  it("answers every call of a response before it continues", async () => {
    event("response.created");
    call("look_at_screen", "c1");
    call("list_flows", "c2");
    event("response.completed");
    await flush();
    expect(sent.map((command) => command.type)).toEqual([
      "response.item.create",
      "response.item.create",
      "response.create",
    ]);
  });

  it("stop refuses the rest of the work but not the next request", async () => {
    event("response.created");
    session.stop();
    call("delete_flow");
    event("response.completed");
    await flush();
    expect(run).not.toHaveBeenCalled();
    expect(JSON.stringify(sent)).toContain("The person stopped the work");

    event("response.created");
    event("response.completed");
    event("response.created");
    call("list_flows", "c3");
    await flush();
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("does not let the model approve what the person has not answered", async () => {
    state().patch({
      review: { id: 1, action: "Delete flow", shownAt: performance.now() + 1 },
    });
    event("response.created");
    call("answer_review", "c1", '{"approve":true}');
    await flush();
    expect(answerReview).not.toHaveBeenCalled();

    await jest.advanceTimersByTimeAsync(100);
    provider.onEvent({ type: "session.input_transcript.delta", delta: "yes" });
    call("answer_review", "c2", '{"approve":true}');
    await flush();
    expect(answerReview).toHaveBeenCalledTimes(1);
  });

  it("does not take the end of the request for an answer", async () => {
    const hear = (delta: string) =>
      provider.onEvent({ type: "session.input_transcript.delta", delta });
    hear("delete");
    state().patch({
      review: { id: 1, action: "Delete flow", shownAt: performance.now() + 1 },
    });
    await jest.advanceTimersByTimeAsync(300);
    hear(" the flow");
    event("response.created");
    call("answer_review", "c1", '{"approve":true}');
    await flush();
    expect(answerReview).not.toHaveBeenCalled();
  });

  it("keeps a request on the flow it was made on, and follows the assistant", async () => {
    openFlow = "a";
    event("response.created");
    openFlow = "b";
    call("add_component", "c1");
    event("response.completed");
    await flush();
    event("response.created");
    call("add_component", "c2");
    await flush();
    expect(run.mock.calls.map((args) => args[3])).toEqual(["a", "a"]);

    run.mockImplementationOnce(async () => {
      openFlow = "new";
      return {};
    });
    call("create_flow", "c3");
    call("add_component", "c4");
    await flush();
    expect(run.mock.calls.at(-1)?.[3]).toBe("new");
    openFlow = null;
  });

  it.each([
    { interrupted: true },
    { error: "That control left the screen." },
    { status: "waiting_for_review" },
  ])("does not follow the person to another flow after %j", async (outcome) => {
    openFlow = "a";
    event("response.created");
    openFlow = "b";
    run.mockResolvedValueOnce(outcome);
    call("click", "c1");
    call("add_component", "c2");
    await flush();
    expect(run.mock.calls.at(-1)?.[3]).toBe("a");
    openFlow = null;
  });

  it("follows its own click to a flow that opens during a later step", async () => {
    openFlow = null;
    event("response.created");
    call("click", "c1");
    event("response.completed");
    await flush();
    event("response.created");
    call("look_at_screen", "c2");
    await flush();
    openFlow = "b";
    call("canvas", "c3");
    await flush();
    expect(run.mock.calls.at(-1)?.[3]).toBe("b");
    openFlow = null;
  });

  it("does not follow a flow the person opened after its click", async () => {
    openFlow = null;
    event("response.created");
    call("click", "c1");
    await flush();
    runner.personTookOver = true;
    openFlow = "b";
    call("canvas", "c2");
    await flush();
    runner.personTookOver = false;
    call("canvas", "c3");
    await flush();
    expect(run.mock.calls.map((args) => args[3])).toEqual([null, null, null]);
    openFlow = null;
  });

  it("follows a click whose page opened late", async () => {
    openFlow = null;
    event("response.created");
    run.mockResolvedValue({ clicked: true });
    call("click", "c1");
    await flush();
    openFlow = "b";
    call("click", "c2");
    call("add_component", "c3");
    await flush();
    expect(run.mock.calls.at(-1)?.[3]).toBe("b");
    openFlow = null;
  });

  it("ends in a tab nobody sees, even with talk around it", async () => {
    const hidden = jest.spyOn(document, "hidden", "get").mockReturnValue(true);
    provider.onSpeaking(true);
    await jest.advanceTimersByTimeAsync(AWAY_AFTER_MS + 1000);
    expect(state().status).toBe("idle");
    hidden.mockRestore();
  });

  it("survives arguments that are not JSON and a tool that throws", async () => {
    run.mockRejectedValue(new Error("boom"));
    jest.spyOn(console, "warn").mockImplementation(() => {});
    event("response.created");
    call("list_flows", "c1", "{oops");
    call("list_flows", "c2");
    await flush();
    const results = JSON.stringify(sent);
    expect(results).toContain("not valid JSON");
    expect(results).toContain("failed in the browser");
    expect(results).not.toContain("boom");
  });

  it.each(["null", "[]", "1"])(
    "goes on after a call whose arguments are %s",
    async (args) => {
      event("response.created");
      call("canvas", "c1", args);
      call("list_flows", "c2");
      await flush();
      expect(JSON.stringify(sent)).toContain("must be a JSON object");
      expect(run).toHaveBeenCalledTimes(1);
    },
  );

  it("keeps the last turns, short, for the next conversation", async () => {
    for (let turn = 0; turn < 20; turn += 1) {
      session.type(`${turn} ${"x".repeat(900)}`);
    }
    session.end();
    const { history } = state();
    expect(history).toHaveLength(12);
    expect(history.at(-1)?.text.startsWith("19 ")).toBe(true);
    expect(history.every(({ text }) => text.length <= 500)).toBe(true);
  });

  it("shows a lost connection", () => {
    provider.onLost();
    expect(state()).toMatchObject({ status: "idle", error: "lost" });
  });
});
