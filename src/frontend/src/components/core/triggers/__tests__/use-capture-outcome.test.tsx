import { renderHook } from "@testing-library/react";
import type {
  TriggerCaptureRead,
  TriggerRead,
} from "@/controllers/API/queries/triggers";
import { useTriggerInspectorStore } from "@/stores/triggerInspectorStore";
import { useCaptureOutcome } from "../hooks/use-capture-outcome";
import { makeTrigger } from "./fixtures";

const mockSetSuccessData = jest.fn();

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ setSuccessData: mockSetSuccessData }),
}));

const withCapture = (capture: Partial<TriggerCaptureRead>): TriggerRead =>
  makeTrigger({
    capture: {
      id: "cap-1",
      trigger_id: "trg-1",
      mode: "observe",
      state: "listening",
      started_at: "2026-12-09T09:55:00Z",
      expires_at: "2026-12-09T10:05:00Z",
      ended_at: null,
      event_id: null,
      end_reason: null,
      started_by_user_id: "user-1",
      ...capture,
    },
  });

const captured = withCapture({ state: "captured", event_id: "evt-9" });
const inspector = () => useTriggerInspectorStore.getState();

describe("useCaptureOutcome", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useTriggerInspectorStore.setState({
      triggerId: null,
      eventId: null,
      startedCaptureIds: [],
    });
  });

  it("opens the captured event in the tab that started listening", () => {
    inspector().markCaptureStarted("cap-1");
    const { rerender } = renderHook(
      ({ trigger }) => useCaptureOutcome(trigger),
      {
        initialProps: { trigger: withCapture({}) },
      },
    );

    rerender({ trigger: captured });

    expect(inspector()).toMatchObject({ triggerId: "trg-1", eventId: "evt-9" });
    expect(inspector().startedCaptureIds).toEqual([]);
    expect(mockSetSuccessData).not.toHaveBeenCalled();
  });

  it("opens it even when the first poll after starting already shows the capture", () => {
    inspector().markCaptureStarted("cap-1");
    renderHook(() => useCaptureOutcome(captured));

    expect(inspector().eventId).toBe("evt-9");
  });

  it("only notifies another tab that watched it listen", () => {
    const { rerender } = renderHook(
      ({ trigger }) => useCaptureOutcome(trigger),
      {
        initialProps: { trigger: withCapture({}) },
      },
    );

    rerender({ trigger: captured });

    expect(inspector().triggerId).toBeNull();
    expect(mockSetSuccessData).toHaveBeenCalledWith({
      title: "Captured an event from Slack on Slack: On Message",
    });
  });

  it("stays quiet about a capture that ended before this page loaded", () => {
    renderHook(() => useCaptureOutcome(captured));

    expect(inspector().triggerId).toBeNull();
    expect(mockSetSuccessData).not.toHaveBeenCalled();
  });

  it("does nothing when the window ends without an event", () => {
    inspector().markCaptureStarted("cap-1");
    const { rerender } = renderHook(
      ({ trigger }) => useCaptureOutcome(trigger),
      {
        initialProps: { trigger: withCapture({}) },
      },
    );

    rerender({
      trigger: withCapture({ state: "timed_out", end_reason: "timed_out" }),
    });

    expect(inspector().triggerId).toBeNull();
    expect(inspector().startedCaptureIds).toEqual([]);
    expect(mockSetSuccessData).not.toHaveBeenCalled();
  });
});
