import { act } from "@testing-library/react";
import { AGENT_TOUCH_MS, useAgentActivityStore } from "../agentActivityStore";

const touched = () =>
  Object.keys(useAgentActivityStore.getState().touchedNodeIds);

describe("useAgentActivityStore", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    useAgentActivityStore.getState().clearTouched();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("marks components and lets the mark fade after a short time", () => {
    act(() => useAgentActivityStore.getState().markTouched(["a", "b"]));
    expect(touched().sort()).toEqual(["a", "b"]);

    act(() => jest.advanceTimersByTime(AGENT_TOUCH_MS));
    expect(touched()).toEqual([]);
  });

  it("keeps a component marked while the agent keeps changing it", () => {
    act(() => useAgentActivityStore.getState().markTouched(["a"]));
    act(() => jest.advanceTimersByTime(AGENT_TOUCH_MS - 100));
    act(() => useAgentActivityStore.getState().markTouched(["a"]));
    act(() => jest.advanceTimersByTime(AGENT_TOUCH_MS - 100));

    expect(touched()).toEqual(["a"]);
  });

  it("clears every mark at once", () => {
    act(() => useAgentActivityStore.getState().markTouched(["a", "b"]));
    act(() => useAgentActivityStore.getState().clearTouched());
    act(() => jest.advanceTimersByTime(AGENT_TOUCH_MS));

    expect(touched()).toEqual([]);
  });
});
