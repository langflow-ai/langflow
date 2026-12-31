import useFlowStore from "@/stores/flowStore";
import { useVoiceControlStore } from "@/stores/voiceControlStore";
import { lookAtScreen } from "../screen-map";
import { type RunnerDeps, ToolRunner } from "../tool-runner";

const state = () => useVoiceControlStore.getState();

/** Shows two buttons that delete something, and one that does not. */
function showPage() {
  document.body.innerHTML = `<button data-testid="delete-a">A</button>
    <button data-testid="delete-b">B</button><button>Open</button>`;
  const buttons = [...document.querySelectorAll("button")];
  buttons.forEach((button, index) => {
    const box = new DOMRect(0, index * 10, 20, 8);
    button.getClientRects = () => [box] as unknown as DOMRectList;
    button.getBoundingClientRect = () => box;
  });
  document.elementFromPoint = (_x, y) => buttons[Math.floor(y / 10)] ?? null;
  lookAtScreen();
  return buttons.map((button) => {
    const pressed = jest.fn();
    button.addEventListener("click", pressed);
    return pressed;
  });
}

describe("ToolRunner", () => {
  let runner: ToolRunner;
  const { signal } = new AbortController();
  const click = (ref: string, by = signal) =>
    runner.run("click", { ref }, by, null);

  beforeEach(() => {
    jest.useFakeTimers();
    window.matchMedia = jest.fn().mockReturnValue({ matches: false });
    state().reset();
    runner = new ToolRunner(() => ({}) as RunnerDeps);
  });

  afterEach(() => {
    runner.dropReview();
    jest.useRealTimers();
  });

  it("keeps the first review until the person answers it", async () => {
    const [first, second] = showPage();
    const asked = click("e1");
    await jest.runOnlyPendingTimersAsync();
    expect(await asked).toMatchObject({ status: "waiting_for_review" });
    const { review } = state();

    const again = click("e2");
    await jest.advanceTimersByTimeAsync(300);
    expect((await again).error).toContain("Another review");
    expect(state().review).toBe(review);

    const answered = runner.answerReview(true, signal);
    await jest.advanceTimersByTimeAsync(300);
    await answered;
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).not.toHaveBeenCalled();

    const next = click("e2");
    await jest.advanceTimersByTimeAsync(300);
    expect(await next).toMatchObject({ status: "waiting_for_review" });
  });

  it("asks again after a review nobody answered", async () => {
    showPage();
    void click("e1");
    await jest.advanceTimersByTimeAsync(61_000);
    expect(state().review).toBeNull();
    const next = click("e2");
    await jest.advanceTimersByTimeAsync(300);
    expect(await next).toMatchObject({ status: "waiting_for_review" });
  });

  describe("a click that opens a flow", () => {
    const openCanvas = (id: string) =>
      useFlowStore.setState({
        onFlowPage: true,
        currentFlow: { id } as never,
      });

    beforeEach(() => {
      const [, , open] = showPage();
      open.mockImplementation(() =>
        window.history.pushState({}, "", "/flow/b/folder/f"),
      );
    });

    afterEach(() => {
      window.history.pushState({}, "", "/");
      useFlowStore.setState({ onFlowPage: false, currentFlow: undefined });
    });

    it("ends when the flow is on the canvas", async () => {
      openCanvas("a");
      const done = jest.fn();
      const result = click("e3").then(done);
      await jest.advanceTimersByTimeAsync(1100);
      expect(done).not.toHaveBeenCalled();
      openCanvas("b");
      await jest.advanceTimersByTimeAsync(100);
      await result;
      expect(done).toHaveBeenCalledWith({
        clicked: true,
        path: "/flow/b/folder/f",
      });
    });

    it("says so when the flow never loads", async () => {
      const result = click("e3");
      await jest.advanceTimersByTimeAsync(11_000);
      expect(await result).toMatchObject({
        clicked: true,
        note: "The flow is still loading.",
      });
    });

    it("stops waiting when the page is left", async () => {
      const result = click("e3");
      await jest.advanceTimersByTimeAsync(1000);
      window.history.pushState({}, "", "/flows");
      await jest.advanceTimersByTimeAsync(100);
      expect(await result).toEqual({ clicked: true, path: "/flows" });
    });
  });

  it("presses nothing once the work is stopped", async () => {
    const [, , open] = showPage();
    const stopping = new AbortController();
    const result = click("e3", stopping.signal).catch(() => "stopped");
    stopping.abort();
    await jest.advanceTimersByTimeAsync(1000);
    expect(await result).toBe("stopped");
    expect(open).not.toHaveBeenCalled();
  });
});
