/**
 * useAssistantSchedule: the open canvas is saved before the server schedules
 * the flow, and the canvas reloads only while that flow is still open.
 */

import { act, renderHook } from "@testing-library/react";

const callOrder: string[] = [];

const saveFlowMock = jest.fn(async () => {
  callOrder.push("save");
});
jest.mock("@/hooks/flows/use-save-flow", () => ({
  __esModule: true,
  default: () => saveFlowMock,
}));

const applyFlowMock = jest.fn();
jest.mock("@/hooks/flows/use-apply-flow-to-canvas", () => ({
  __esModule: true,
  default: () => applyFlowMock,
}));

const postMock = jest.fn(async (url: string, _body: unknown) => {
  callOrder.push(`post ${url}`);
  return { data: { state: "active" } };
});
const getMock = jest.fn(async (url: string) => {
  callOrder.push(`get ${url}`);
  return {
    data: { id: "flow-1", data: { nodes: [{ id: "ScheduleTrigger-1" }] } },
  };
});
jest.mock("@/controllers/API/api", () => ({
  api: {
    post: (url: string, body: unknown) => postMock(url, body),
    get: (url: string) => getMock(url),
  },
}));
jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: (key: string) =>
    ({
      AGENTIC_ACTIONS_SCHEDULE: "/api/v1/agentic/actions/schedule",
      FLOWS: "/api/v1/flows",
    })[key],
}));

let openFlowId = "flow-1";
jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: { getState: () => ({ currentFlowId: openFlowId }) },
}));

import { useAssistantSchedule } from "../use-assistant-schedule";

const REQUEST = {
  flow_id: "flow-1",
  cron: "",
  interval_minutes: 60,
  timezone: "UTC",
};

describe("useAssistantSchedule", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    callOrder.length = 0;
    openFlowId = "flow-1";
  });

  it("should_save_the_canvas_before_the_server_schedules_the_flow", async () => {
    const { result } = renderHook(() => useAssistantSchedule());

    await act(() => result.current(REQUEST));

    expect(callOrder).toEqual([
      "save",
      "post /api/v1/agentic/actions/schedule",
      "get /api/v1/flows/flow-1",
    ]);
    expect(postMock).toHaveBeenCalledWith(
      "/api/v1/agentic/actions/schedule",
      REQUEST,
    );
    expect(applyFlowMock).toHaveBeenCalledWith(
      expect.objectContaining({ id: "flow-1" }),
      { fitView: false },
    );
  });

  it("should_not_reload_a_canvas_that_now_shows_another_flow", async () => {
    openFlowId = "flow-2";
    const { result } = renderHook(() => useAssistantSchedule());

    await act(() => result.current(REQUEST));

    expect(postMock).toHaveBeenCalled();
    expect(applyFlowMock).not.toHaveBeenCalled();
  });

  it("should_not_schedule_when_the_canvas_cannot_be_saved", async () => {
    saveFlowMock.mockRejectedValueOnce(new Error("conflict"));
    const { result } = renderHook(() => useAssistantSchedule());

    await expect(result.current(REQUEST)).rejects.toThrow("conflict");

    expect(postMock).not.toHaveBeenCalled();
    expect(applyFlowMock).not.toHaveBeenCalled();
  });
});
