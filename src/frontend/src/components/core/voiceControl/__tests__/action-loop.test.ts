import type {
  ActionItem,
  ActionStep,
} from "@/controllers/API/queries/voice-control/voice-control-api";
import { ActionLoop } from "../action-loop";
import type { BackendEvent } from "../live-events";

const call = (name: string, call_id = "c1") => ({
  call_id,
  name,
  arguments: "{}",
});
const step = (text: string, ...calls: ActionStep["calls"]): ActionStep => ({
  text,
  calls,
  message: { content: text },
});

describe("ActionLoop", () => {
  let decide: jest.Mock;
  let asked: ActionItem[][];
  let answers: ((answer: ActionStep) => void)[];
  let refuse: ((error: Error) => void)[];
  let events: [string, BackendEvent["type"]][];
  const speak = jest.fn();
  let loop: ActionLoop;
  const flush = () => jest.advanceTimersByTimeAsync(0);
  const answer = async (value: ActionStep) => {
    answers.shift()?.(value);
    refuse.shift();
    await flush();
  };

  beforeEach(() => {
    jest.useFakeTimers();
    jest.clearAllMocks();
    asked = [];
    answers = [];
    refuse = [];
    events = [];
    decide = jest.fn(
      (items: ActionItem[], signal: AbortSignal) =>
        new Promise<ActionStep>((resolve, reject) => {
          asked.push([...items]);
          answers.push(resolve);
          refuse.push(reject);
          signal.addEventListener("abort", () => {
            answers.shift();
            refuse.shift();
            reject(signal.reason);
          });
        }),
    );
    loop = new ActionLoop({
      decide,
      emit: (key, event) => events.push([key, event.type]),
      speak,
    });
  });

  afterEach(() => jest.useRealTimers());

  it("runs the tools a model asks for and speaks its last words", async () => {
    loop.hear("Person", "open the ");
    loop.hear("Person", "settings");
    loop.request("d1");
    await flush();
    expect(asked[0]).toEqual([
      { role: "user", text: "Person: open the settings" },
    ]);
    await answer(step("", call("go_to_page")));
    expect(events.map(([, type]) => type)).toEqual([
      "response.created",
      "response.output_item.done",
      "response.completed",
    ]);
    loop.result("c1", "go_to_page", "{}");
    loop.resume();
    await flush();
    expect(asked[1].map(({ role }) => role)).toEqual([
      "user",
      "assistant",
      "tool",
    ]);
    await answer(step("Done."));
    expect(speak).toHaveBeenCalledWith("d1", "Done.");
  });

  it("waits for a transcript that arrives after the request", async () => {
    loop.request("d1");
    await jest.advanceTimersByTimeAsync(300);
    expect(decide).not.toHaveBeenCalled();
    loop.hear("Person", "undo");
    await jest.advanceTimersByTimeAsync(100);
    expect(asked[0]).toEqual([{ role: "user", text: "Person: undo" }]);
  });

  it("asks again at once with what the person adds", async () => {
    loop.hear("Person", "create a flow");
    loop.request("d1");
    await flush();
    loop.hear("Person", "with an agent");
    loop.request("d2");
    await flush();
    expect(asked).toHaveLength(2);
    expect(asked[1].at(-1)).toEqual({
      role: "user",
      text: "Person: with an agent",
    });
    await answer(step("Created."));
    expect(speak).toHaveBeenCalledTimes(1);
    expect(speak).toHaveBeenCalledWith("d2", "Created.");
  });

  it("stops without a word and starts clean on the next request", async () => {
    loop.hear("Person", "build it");
    loop.request("d1");
    await flush();
    await answer(step("", call("add_component")));
    loop.stop();
    loop.hear("Person", "open settings");
    loop.request("d2");
    loop.result("c1", "add_component", "stopped");
    loop.resume();
    await flush();
    expect(speak).not.toHaveBeenCalled();
    expect(asked).toHaveLength(2);
    expect(events.at(-1)).toEqual(["action-2", "response.created"]);
  });

  it("says so when the model fails", async () => {
    loop.hear("Person", "hi");
    loop.request("d1");
    await flush();
    refuse[0](new Error("502"));
    await flush();
    expect(speak).toHaveBeenCalledWith(
      "d1",
      expect.stringContaining("did not answer"),
    );
    expect(events.at(-1)?.[1]).toBe("response.completed");
  });

  it("ends work that never finishes", async () => {
    loop.hear("Person", "loop");
    loop.request("d1");
    await flush();
    for (let turn = 0; turn < 60 && answers.length > 0; turn += 1) {
      await answer(step("", call("scroll", `c${turn}`)));
      loop.result(`c${turn}`, "scroll", "{}");
      loop.resume();
      await flush();
    }
    expect(decide).toHaveBeenCalledTimes(40);
    expect(speak).toHaveBeenCalledWith(
      "d1",
      expect.stringContaining("too many steps"),
    );
  });

  it("asks nothing once the conversation is over", async () => {
    loop.hear("Person", "hi");
    loop.close();
    loop.request("d1");
    await jest.advanceTimersByTimeAsync(5000);
    expect(decide).not.toHaveBeenCalled();
  });
});
