/**
 * useAssistantSchedule: the canvas is saved and locked while the server
 * schedules the flow, reloads only while that flow is still open, and every
 * outcome comes back as a name the card can show in the person's language.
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
  return {
    data: { state: "active", component_id: "ScheduleTrigger-1" } as Record<
      string,
      unknown
    >,
  };
});
const getMock = jest.fn(async (url: string) => {
  callOrder.push(`get ${url}`);
  return {
    data: {
      id: "flow-1",
      data: {
        nodes: [{ id: "ScheduleTrigger-1", position: { x: -480, y: -175 } }],
      },
    },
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

const setCenterMock = jest.fn();
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({
      reactFlowInstance: { setCenter: setCenterMock, getZoom: () => 1.4 },
    }),
  },
}));

let openFlowId = "flow-1";
jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: { getState: () => ({ currentFlowId: openFlowId }) },
}));

const lockStates: boolean[] = [];
jest.mock("@/stores/assistantManagerStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({
      setAssistantProcessing: (locked: boolean) => {
        callOrder.push(locked ? "lock" : "unlock");
        lockStates.push(locked);
      },
    }),
  },
}));

import { useAssistantSchedule } from "../use-assistant-schedule";

const REQUEST = {
  flow_id: "flow-1",
  cron: "",
  interval_minutes: 60,
  timezone: "UTC",
};

function rejectWith(code: string) {
  return { response: { status: 400, data: { detail: { code } } } };
}

async function run() {
  const { result } = renderHook(() => useAssistantSchedule());
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current(REQUEST);
  });
  return outcome;
}

describe("useAssistantSchedule", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    callOrder.length = 0;
    lockStates.length = 0;
    openFlowId = "flow-1";
  });

  it("should_lock_and_save_the_canvas_before_the_server_edits_the_flow", async () => {
    expect(await run()).toBe("done");

    expect(callOrder).toEqual([
      "lock",
      "save",
      "post /api/v1/agentic/actions/schedule",
      "get /api/v1/flows/flow-1",
      "unlock",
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

  it("should_pan_to_the_new_schedule_component_without_changing_the_zoom", async () => {
    await run();

    const [x, y, options] = setCenterMock.mock.calls[0];
    expect(x).toBe(-480 + 384 / 2);
    expect(y).toBeGreaterThan(-175);
    expect(options).toEqual(expect.objectContaining({ zoom: 1.4 }));
  });

  it("should_not_reload_a_canvas_that_now_shows_another_flow", async () => {
    openFlowId = "flow-2";

    expect(await run()).toBe("done");

    expect(applyFlowMock).not.toHaveBeenCalled();
    expect(setCenterMock).not.toHaveBeenCalled();
  });

  it("should_not_schedule_when_the_canvas_cannot_be_saved", async () => {
    saveFlowMock.mockRejectedValueOnce(new Error("conflict"));

    expect(await run()).toBe("notSaved");

    expect(postMock).not.toHaveBeenCalled();
    expect(lockStates).toEqual([true, false]);
  });

  it("should_show_the_schedule_another_tab_added_when_the_flow_already_has_one", async () => {
    postMock.mockRejectedValueOnce(rejectWith("already_scheduled"));
    getMock.mockResolvedValueOnce({
      data: {
        id: "flow-1",
        data: {
          nodes: [
            {
              id: "ScheduleTrigger-9",
              position: { x: 100, y: 50 },
              data: { type: "ScheduleTrigger" },
            },
          ],
        },
      },
    } as never);

    expect(await run()).toBe("alreadyScheduled");

    expect(applyFlowMock).toHaveBeenCalledWith(
      expect.objectContaining({ id: "flow-1" }),
      { fitView: false },
    );
    expect(setCenterMock.mock.calls[0][0]).toBe(100 + 384 / 2);
    expect(lockStates).toEqual([true, false]);
  });

  it.each([
    ["not_found", "notFound"],
    ["invalid_schedule", "invalidSchedule"],
    ["schedule_failed", "failed"],
    ["anything_else", "failed"],
  ])("should_name_a_%s_refusal_%s", async (code, outcome) => {
    postMock.mockRejectedValueOnce(rejectWith(code));

    expect(await run()).toBe(outcome);

    expect(applyFlowMock).not.toHaveBeenCalled();
    expect(lockStates).toEqual([true, false]);
  });

  it("should_report_a_flow_changed_by_another_save", async () => {
    postMock.mockResolvedValueOnce({
      data: { state: "paused", warning: "Another edit dropped the node" },
    });

    expect(await run()).toBe("changed");

    expect(applyFlowMock).toHaveBeenCalled();
  });

  it("should_count_a_schedule_as_done_even_when_the_canvas_cannot_reload", async () => {
    getMock.mockRejectedValueOnce(new Error("network"));

    expect(await run()).toBe("reloadFailed");

    expect(lockStates).toEqual([true, false]);
  });
});
