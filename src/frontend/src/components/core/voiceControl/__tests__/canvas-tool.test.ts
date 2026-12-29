import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import { runCanvasAction } from "../canvas-tool";

jest.mock("../flow-canvas", () => ({
  openFlowId: () => "flow-1",
  waitUntil: async (done: () => boolean) => {
    for (let turn = 0; turn < 20 && !done(); turn += 1) await Promise.resolve();
    return done();
  },
}));

const node = (id: string, type: string) => ({
  id,
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: { id, type },
});

const send = (sendMessage: () => Promise<void>) =>
  runCanvasAction(
    { action: "run", message: "Hi" },
    { sendMessage, trackRun: jest.fn(), announce: jest.fn() },
    new AbortController().signal,
  );

/** A run that starts, as the store marks it, and then does `work`. */
const run = (work: () => Promise<void>) =>
  send(async () => {
    useFlowStore.setState({ isBuilding: true });
    try {
      await work();
    } finally {
      useFlowStore.setState({ isBuilding: false });
    }
  });

const FAKE_KEY = `sk-${"a1".repeat(12)}`; // pragma: allowlist secret

describe("running the open flow with a message", () => {
  beforeEach(() => {
    useFlowStore.setState({
      nodes: [node("in", "ChatInput"), node("out", "ChatOutput")],
      isBuilding: false,
      buildInfo: null,
      flowPool: {
        out: [{ data: { results: { message: { text: "Hello!" } } } }],
      },
    } as unknown as Parameters<typeof useFlowStore.setState>[0]);
  });

  it("reports the answer of a silent run, which leaves no build info", async () => {
    await expect(run(async () => {})).resolves.toEqual({
      status: "succeeded",
      output: "Hello!",
    });
  });

  it("says why a run was refused", async () => {
    const refuse = async () => {
      useAlertStore.setState({
        errorData: {
          title: "Oops",
          list: ["Agent is missing Language Model."],
        },
      });
      throw new Error("Invalid components");
    };
    await expect(run(refuse)).resolves.toEqual({
      status: "failed",
      errors: ["Agent is missing Language Model."],
    });
  });

  it("reports the errors of a run that failed", async () => {
    const fail = async () =>
      useFlowStore.setState({ buildInfo: { success: false, error: ["Boom"] } });
    await expect(run(fail)).resolves.toEqual({
      status: "failed",
      errors: ["Boom"],
    });
  });

  it("does not pass off the last answer as this one when the run is blocked", async () => {
    const result = await send(async () => {});
    expect(result.status).toBe("did not start");
    expect(JSON.stringify(result)).not.toContain("Hello!");
  });

  it("hides a key in the answer and in the errors", async () => {
    useFlowStore.setState({
      flowPool: {
        out: [
          { data: { results: { message: { text: `It is ${FAKE_KEY}` } } } },
        ],
      },
    } as unknown as Parameters<typeof useFlowStore.setState>[0]);
    await expect(run(async () => {})).resolves.toMatchObject({
      output: "It is [hidden]",
    });
    const fail = async () =>
      useFlowStore.setState({
        buildInfo: { success: false, error: [`Bad key ${FAKE_KEY}`] },
      });
    await expect(run(fail)).resolves.toMatchObject({
      errors: ["Bad key [hidden]"],
    });
  });
});
