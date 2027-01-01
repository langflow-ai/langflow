import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type {
  TriggerCaptureRead,
  TriggerRead,
} from "@/controllers/API/queries/triggers";
import { useTriggerInspectorStore } from "@/stores/triggerInspectorStore";
import { axe } from "@/utils/a11y-test";
import TriggerListenControl from "../TriggerListenControl";
import { makeTrigger } from "./fixtures";

const mockStart = jest.fn();
const mockCancel = jest.fn();
const mockSetErrorData = jest.fn();
let mockStartOptions: {
  onStarted?: (capture: TriggerCaptureRead) => void;
} = {};

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/components/common/shadTooltipComponent", () => ({
  __esModule: true,
  default: ({
    children,
    content,
  }: {
    children: React.ReactNode;
    content?: string;
  }) => <div data-tooltip={content}>{children}</div>,
}));
jest.mock("@/controllers/API/queries/triggers", () => ({
  useStartTriggerCaptureMutation: (options: typeof mockStartOptions) => {
    mockStartOptions = options ?? {};
    return {
      mutateAsync: async (id: string) => {
        const capture = await mockStart(id);
        mockStartOptions.onStarted?.(capture);
        return capture;
      },
      isPending: false,
    };
  },
  useCancelTriggerCaptureMutation: () => ({
    mutateAsync: mockCancel,
    isPending: false,
  }),
}));
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ setErrorData: mockSetErrorData }),
}));

const NOW = Date.parse("2026-12-09T10:00:00Z");

const makeCapture = (
  overrides: Partial<TriggerCaptureRead> = {},
): TriggerCaptureRead => ({
  id: "cap-1",
  trigger_id: "trg-1",
  mode: "observe",
  state: "listening",
  started_at: "2026-12-09T09:59:41Z",
  // 9 minutes 41 seconds left at NOW.
  expires_at: "2026-12-09T10:09:41Z",
  ended_at: null,
  event_id: null,
  end_reason: null,
  started_by_user_id: "user-1",
  ...overrides,
});

/** An active Slack trigger the caller may listen on. */
const idle = (overrides: Partial<TriggerRead> = {}) =>
  makeTrigger({
    allowed_actions: ["pause", "test", "listen", "replay", "delete"],
    ...overrides,
  });

/** The same trigger while a capture is open: stop_listening replaces listen. */
const listening = (capture: Partial<TriggerCaptureRead> = {}) =>
  makeTrigger({
    allowed_actions: ["pause", "test", "stop_listening", "replay", "delete"],
    capture: makeCapture(capture),
  });

const ended = (capture: Partial<TriggerCaptureRead>, sample?: string) =>
  idle({
    capture: makeCapture({ ended_at: "2026-12-09T10:02:00Z", ...capture }),
    sample_event_id: sample ?? null,
  });

const status = () => screen.getByTestId("trigger-listen-status");

describe("TriggerListenControl", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.useFakeTimers({ now: NOW, doNotFake: ["queueMicrotask"] });
    useTriggerInspectorStore.setState({
      triggerId: null,
      eventId: null,
      startedCaptureIds: [],
    });
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  const user = () =>
    userEvent.setup({ advanceTimers: jest.advanceTimersByTime });

  it("renders nothing for a trigger that can't listen, such as a schedule", () => {
    const { container } = render(
      <TriggerListenControl
        trigger={makeTrigger({
          kind: "schedule",
          provider: null,
          allowed_actions: ["pause", "test", "delete"],
        })}
      />,
    );

    expect(container).toBeEmptyDOMElement();
  });

  it("offers Listen with a tooltip that sets it apart from the synthetic test", () => {
    render(<TriggerListenControl layout="button" trigger={idle()} />);
    const listen = screen.getByRole("button", {
      name: "Listen for test event",
    });

    expect(listen).not.toHaveAttribute("aria-disabled");
    expect(listen.closest("[data-tooltip]")).toHaveAttribute(
      "data-tooltip",
      "Waits for one real event from Slack.",
    );
    expect(screen.queryByTestId("trigger-listen-status")).toBeNull();
  });

  it("says a trigger that is off keeps the event as a sample", () => {
    render(
      <TriggerListenControl
        layout="button"
        trigger={idle({
          state: "paused",
          reason: "paused",
          allowed_actions: ["resume", "test", "listen", "delete"],
        })}
      />,
    );

    expect(
      screen
        .getByRole("button", { name: "Listen for test event" })
        .closest("[data-tooltip]"),
    ).toHaveAttribute(
      "data-tooltip",
      "Waits for one real event from Slack and keeps it as a sample without running the flow.",
    );
  });

  it("keeps a sample-only window listening while the push source it armed subscribes", () => {
    render(
      <TriggerListenControl
        trigger={makeTrigger({
          state: "pending",
          reason: "pending",
          last_error: null,
          allowed_actions: ["resume", "test", "stop_listening", "delete"],
          capture: makeCapture({ mode: "sample_only" }),
        })}
      />,
    );

    expect(screen.getByTestId("trigger-listen")).toHaveAttribute(
      "data-state",
      "listening",
    );
    expect(status()).toHaveTextContent(
      "The flow won't run. The event is kept as a sample.",
    );
  });

  it("starts listening and remembers that this tab started it", async () => {
    mockStart.mockResolvedValue(makeCapture({ id: "cap-new" }));
    render(<TriggerListenControl layout="button" trigger={idle()} />);

    await user().click(
      screen.getByRole("button", { name: "Listen for test event" }),
    );

    expect(mockStart).toHaveBeenCalledWith("trg-1");
    expect(useTriggerInspectorStore.getState().startedCaptureIds).toEqual([
      "cap-new",
    ]);
  });

  it("explains a refused start in the reader's language", async () => {
    mockStart.mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            code: "listener_unavailable",
            message: "No listener process is running.",
          },
        },
      },
    });
    render(<TriggerListenControl layout="button" trigger={idle()} />);

    await user().click(
      screen.getByRole("button", { name: "Listen for test event" }),
    );

    expect(mockSetErrorData).toHaveBeenCalledWith({
      title: "Couldn't listen for an event on Slack: On Message",
      list: [
        "No trigger listener is running, so this trigger can't receive events.",
      ],
    });
    expect(useTriggerInspectorStore.getState().startedCaptureIds).toEqual([]);
  });

  it("keeps a blocked Listen focusable, says why, and sends nothing", async () => {
    render(
      <TriggerListenControl
        layout="button"
        trigger={makeTrigger({
          state: "paused",
          reason: "paused",
          allowed_actions: ["resume", "delete"],
          blocked_actions: { test: "paused", listen: "paused" },
        })}
      />,
    );
    const listen = screen.getByRole("button", {
      name: "Listen for test event",
    });

    expect(listen).toHaveAttribute("aria-disabled", "true");
    expect(listen).toHaveAccessibleDescription("Resume the trigger first.");
    await user().click(listen);
    expect(mockStart).not.toHaveBeenCalled();
  });

  it("shows that it is listening, counts down, and keeps the clock out of the live region", async () => {
    // The node sits inside the canvas landmark in the app.
    render(
      <main>
        <TriggerListenControl trigger={listening()} />
      </main>,
    );

    expect(screen.getByTestId("trigger-listen")).toHaveAttribute(
      "data-state",
      "listening",
    );
    expect(status()).toHaveAttribute("aria-live", "polite");
    expect(status()).toHaveTextContent("Listening for an event…");
    expect(status()).toHaveTextContent(
      "The trigger is on, so the event also runs the flow.",
    );
    expect(status()).toHaveTextContent(
      "Only real events from the provider are captured. “Send test event” won’t stop listening.",
    );
    const countdown = screen.getByRole("timer");
    expect(countdown).toHaveTextContent("Stops in 9:41");
    expect(status()).not.toContainElement(countdown);

    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(countdown).toHaveTextContent("Stops in 9:40");
    // axe schedules its own timers.
    jest.useRealTimers();
    expect(await axe(document.body)).toHaveNoViolations();
  });

  it("stops listening when the builder cancels", async () => {
    mockCancel.mockResolvedValue(undefined);
    render(<TriggerListenControl trigger={listening()} />);

    expect(
      screen.queryByRole("button", { name: "Listen for test event" }),
    ).toBeNull();
    await user().click(screen.getByRole("button", { name: "Stop listening" }));

    expect(mockCancel).toHaveBeenCalledWith("trg-1");
  });

  it("warns, without ending the window, when no listener process is running", () => {
    render(
      <TriggerListenControl
        trigger={{ ...listening(), reason: "listener_unavailable" }}
      />,
    );

    expect(status()).toHaveTextContent("No trigger listener is running");
    expect(screen.getByRole("timer")).toBeInTheDocument();
  });

  it("reads a window past its expiry as timed out before the next poll", () => {
    render(
      <TriggerListenControl
        trigger={listening({
          started_at: "2026-12-09T09:49:00Z",
          expires_at: "2026-12-09T09:59:00Z",
        })}
      />,
    );

    expect(screen.queryByRole("timer")).toBeNull();
    expect(status()).toHaveTextContent(
      "No event arrived in 10 minutes. Check that Slack is sending events to this trigger, then listen again.",
    );
    // The server still offers stop_listening, so a browser clock that runs
    // ahead never leaves the builder without a way to cancel.
    expect(
      screen.getByRole("button", { name: "Stop listening" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Listen for test event" }),
    ).toBeNull();
  });

  it("offers Listen once the server says the window ended, even if the browser's clock lags", () => {
    render(
      <TriggerListenControl
        layout="button"
        trigger={idle({
          capture: makeCapture({
            state: "timed_out",
            end_reason: "timed_out",
            ended_at: "2026-12-09T09:59:30Z",
            // Still in the future on this browser's clock.
            expires_at: "2026-12-09T10:00:30Z",
            started_at: "2026-12-09T09:50:30Z",
          }),
        })}
      />,
    );

    expect(screen.queryByRole("timer")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Listen for test event" }),
    ).toBeInTheDocument();
  });

  it("stops claiming to listen once the trigger leaves active, before the server ends the window", () => {
    render(
      <TriggerListenControl
        trigger={makeTrigger({
          state: "paused",
          reason: "paused",
          allowed_actions: ["resume", "stop_listening", "delete"],
          blocked_actions: { test: "paused" },
          capture: makeCapture(),
        })}
      />,
    );

    expect(screen.getByTestId("trigger-listen")).toHaveAttribute(
      "data-state",
      "failed",
    );
    expect(status()).toHaveTextContent(
      "Stopped listening.Paused. Resume to start listening again.",
    );
    expect(status()).not.toHaveTextContent("Listening for an event…");
    expect(status()).not.toHaveTextContent("The trigger is on");
    expect(screen.queryByRole("timer")).toBeNull();
    // Canceling stays possible while the server holds the window open.
    expect(
      screen.getByRole("button", { name: "Stop listening" }),
    ).toBeInTheDocument();
  });

  it("announces the capture without adding actions to the node", () => {
    const { rerender } = render(<TriggerListenControl trigger={listening()} />);
    const region = status();

    rerender(
      <TriggerListenControl
        trigger={ended({ state: "captured", event_id: "evt-9" }, "evt-9")}
      />,
    );

    expect(status()).toBe(region);
    expect(region).toHaveTextContent("Captured an event from Slack.");
    expect(region).toHaveTextContent(
      "The trigger is on, so this event also ran the flow.",
    );
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("says a sample-only capture did not run the flow", () => {
    render(
      <TriggerListenControl
        trigger={ended(
          { state: "captured", mode: "sample_only", event_id: "evt-9" },
          "evt-9",
        )}
      />,
    );

    expect(status()).toHaveTextContent(
      "Saved as a sample. The flow didn't run.",
    );
  });

  it.each([
    [{ state: "canceled", end_reason: "canceled" }, "Stopped listening."],
    [
      {
        state: "timed_out",
        end_reason: "timed_out",
        started_at: "2026-12-09T09:00:00Z",
        expires_at: "2026-12-09T09:01:00Z",
      },
      "No event arrived in 1 minute. Check that Slack is sending events to this trigger, then listen again.",
    ],
    [
      { state: "failed", end_reason: "needs_reconnect" },
      "Stopped listening.The connection was revoked or expired. Reconnect, then resume.",
    ],
    [
      { state: "failed", end_reason: "something_new" },
      "Stopped listening.The trigger stopped receiving events.",
    ],
  ] as const)("explains how the window ended: %o", (capture, text) => {
    render(<TriggerListenControl trigger={ended(capture)} />);

    expect(status()).toHaveTextContent(text);
    expect(screen.queryByRole("button", { name: "View sample" })).toBeNull();
  });

  it("adds the stored error under a provider failure", () => {
    render(
      <TriggerListenControl
        trigger={{
          ...ended({ state: "failed", end_reason: "error" }),
          state: "error",
          reason: "error",
          last_error: "Slack revoked the app token.",
        }}
      />,
    );

    expect(status()).toHaveTextContent(
      "Stopped listening.Stopped by an error. It clears once the cause is fixed.Slack revoked the app token.",
    );
  });

  it("keeps a later error out of an earlier failure's outcome", () => {
    render(
      <TriggerListenControl
        trigger={{
          ...ended({ state: "failed", end_reason: "needs_reconnect" }),
          state: "error",
          reason: "error",
          last_error: "Slack revoked the app token.",
        }}
      />,
    );

    expect(status()).toHaveTextContent(
      "Stopped listening.The connection was revoked or expired. Reconnect, then resume.",
    );
    expect(status()).not.toHaveTextContent("Slack revoked the app token.");
  });

  it("drops an outcome from long ago and explains how to listen again", () => {
    render(
      <TriggerListenControl
        trigger={ended(
          {
            state: "failed",
            end_reason: "needs_reconnect",
            ended_at: "2026-12-02T10:00:00Z",
          },
          "evt-1",
        )}
      />,
    );

    expect(screen.getByTestId("trigger-listen")).toHaveAttribute(
      "data-state",
      "idle",
    );
    expect(status()).toBeEmptyDOMElement();
    expect(screen.getByText(/Open the status badge/)).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("keeps the outcome of a window it watched, however long ago it ended", () => {
    const { rerender } = render(<TriggerListenControl trigger={listening()} />);

    rerender(
      <TriggerListenControl
        trigger={ended({
          state: "canceled",
          end_reason: "canceled",
          ended_at: "2026-12-02T10:00:00Z",
        })}
      />,
    );

    expect(screen.getByTestId("trigger-listen")).toHaveAttribute(
      "data-state",
      "canceled",
    );
    expect(status()).toHaveTextContent("Stopped listening.");
  });

  it("explains an admin pause on the node even after an earlier capture", async () => {
    const trigger = idle({
      state: "paused",
      reason: "paused_by_admin",
      allowed_actions: ["resume"],
      blocked_actions: { listen: "paused_by_admin" },
      capture: makeCapture({
        state: "canceled",
        ended_at: "2026-12-09T09:59:00Z",
      }),
    });
    const reason =
      "An admin paused this trigger. Resume it before listening for a sample.";
    const { rerender } = render(<TriggerListenControl trigger={trigger} />);
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(status()).toHaveTextContent("Stopped listening.");
    rerender(<TriggerListenControl layout="button" trigger={trigger} />);
    const start = screen.getByRole("button", { name: "Listen for test event" });
    expect(start).toHaveAccessibleDescription(reason);
    await user().click(start);
    expect(mockStart).not.toHaveBeenCalled();
  });

  it("renders only the action in the badge popover", () => {
    render(<TriggerListenControl trigger={listening()} layout="button" />);

    expect(screen.getByTestId("trigger-node-stop-listening")).toHaveTextContent(
      "Stop listening",
    );
    expect(screen.queryByTestId("trigger-listen-status")).toBeNull();
    expect(screen.queryByRole("timer")).toBeNull();
  });
});
