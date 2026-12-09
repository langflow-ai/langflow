import { useTriggerInspectorStore } from "../triggerInspectorStore";

const store = () => useTriggerInspectorStore.getState();

describe("triggerInspectorStore", () => {
  beforeEach(() => {
    useTriggerInspectorStore.setState({
      triggerId: null,
      eventId: null,
      startedCaptureIds: [],
    });
  });

  it("opens a trigger's drawer on the newest event or on a given one", () => {
    store().open("trg-1");
    expect(store()).toMatchObject({ triggerId: "trg-1", eventId: null });

    store().open("trg-1", "evt-9");
    expect(store()).toMatchObject({ triggerId: "trg-1", eventId: "evt-9" });

    store().close();
    expect(store()).toMatchObject({ triggerId: null, eventId: null });
  });

  it("answers once that this tab started a capture", () => {
    store().markCaptureStarted("cap-1");
    store().markCaptureStarted("cap-1");
    expect(store().startedCaptureIds).toEqual(["cap-1"]);

    expect(store().takeCaptureStarted("cap-1")).toBe(true);
    expect(store().takeCaptureStarted("cap-1")).toBe(false);
    expect(store().takeCaptureStarted("cap-other")).toBe(false);
  });
});
