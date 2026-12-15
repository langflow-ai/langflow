import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { TriggerCaptureRead } from "@/controllers/API/queries/triggers";
import { useTriggerInspectorStore } from "@/stores/triggerInspectorStore";
import TriggerNodeBadge from "../TriggerNodeBadge";
import { makeTrigger } from "./fixtures";

jest.unmock("@/components/common/shadTooltipComponent");
jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("../hooks/use-trigger-action-runner", () => ({
  useTriggerActionRunner: () => ({
    run: jest.fn(),
    busyId: null,
    dialogs: null,
  }),
}));
jest.mock("../eventsDrawer", () => ({
  __esModule: true,
  default: ({
    trigger,
    initialEventId,
  }: {
    trigger: { id: string } | null;
    initialEventId: string | null;
  }) =>
    trigger ? (
      <div data-testid="drawer">{`${trigger.id}:${initialEventId}`}</div>
    ) : null,
}));
jest.mock("@/controllers/API/queries/triggers", () => ({
  useTriggerPollingInterval: () => 5000,
  useStartTriggerCaptureMutation: () => ({ isPending: false }),
  useCancelTriggerCaptureMutation: () => ({ isPending: false }),
}));
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ setSuccessData: jest.fn() }),
}));

const capture = (
  overrides: Partial<TriggerCaptureRead>,
): TriggerCaptureRead => ({
  id: "cap-1",
  trigger_id: "trg-1",
  mode: "observe",
  state: "listening",
  started_at: new Date(Date.now() - 60_000).toISOString(),
  expires_at: new Date(Date.now() + 540_000).toISOString(),
  ended_at: null,
  event_id: null,
  end_reason: null,
  started_by_user_id: "user-1",
  ...overrides,
});

describe("TriggerNodeBadge", () => {
  beforeEach(() => {
    useTriggerInspectorStore.setState({
      triggerId: null,
      eventId: null,
      startedCaptureIds: [],
    });
  });

  it("reads Listening while a capture is open, and the state label otherwise", () => {
    const { rerender } = render(
      <TriggerNodeBadge trigger={makeTrigger({ capture: capture({}) })} />,
      { wrapper: TooltipProvider },
    );
    const badge = screen.getByTestId("trigger-node-badge");
    expect(badge).toHaveAccessibleName(
      "Trigger state: Listening. Show details.",
    );

    rerender(
      <TriggerNodeBadge
        trigger={makeTrigger({
          capture: capture({ state: "canceled", end_reason: "canceled" }),
        })}
      />,
    );
    expect(badge).toHaveAccessibleName("Trigger state: Active. Show details.");
  });

  it("reads the trigger's state, not Listening, once it leaves active with a window still open", () => {
    render(
      <TriggerNodeBadge
        trigger={makeTrigger({
          state: "paused",
          reason: "paused",
          allowed_actions: ["resume", "stop_listening", "delete"],
          capture: capture({}),
        })}
      />,
      { wrapper: TooltipProvider },
    );
    const badge = screen.getByTestId("trigger-node-badge");

    expect(badge).toHaveAccessibleName("Trigger state: Paused. Show details.");
  });

  it("focuses the popover without showing a tooltip until Test receives focus", async () => {
    const user = userEvent.setup();
    render(
      <TooltipProvider>
        <TriggerNodeBadge
          trigger={makeTrigger({ allowed_actions: ["test", "listen"] })}
        />
      </TooltipProvider>,
    );
    await user.click(screen.getByTestId("trigger-node-badge"));
    expect(screen.getByRole("dialog")).toHaveFocus();
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.tab();
    expect(screen.getByTestId("trigger-node-test")).toHaveFocus();
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "Runs the flow with a synthetic example event.",
    );
    await user.tab();
    expect(screen.getByTestId("trigger-node-listen")).toHaveFocus();
  });

  it("reopens an earlier sample from the badge after a later window ends empty", async () => {
    const user = userEvent.setup();
    render(
      <TooltipProvider>
        <TriggerNodeBadge
          trigger={makeTrigger({
            sample_event_id: "evt-9",
            capture: capture({ state: "canceled" }),
          })}
        />
      </TooltipProvider>,
    );
    await user.click(screen.getByTestId("trigger-node-badge"));
    await user.click(screen.getByRole("button", { name: "View sample" }));
    expect(screen.getByTestId("drawer")).toHaveTextContent("trg-1:evt-9");
    expect(screen.queryByTestId("trigger-node-popover")).toBeNull();
  });

  it("opens its drawer on the event the store names, and only for its own trigger", () => {
    render(<TriggerNodeBadge trigger={makeTrigger()} />, {
      wrapper: TooltipProvider,
    });
    expect(screen.queryByTestId("drawer")).toBeNull();

    act(() => useTriggerInspectorStore.getState().open("other", "evt-1"));
    expect(screen.queryByTestId("drawer")).toBeNull();

    act(() => useTriggerInspectorStore.getState().open("trg-1", "evt-9"));
    expect(screen.getByTestId("drawer")).toHaveTextContent("trg-1:evt-9");
  });

  it("forgets an open drawer when the node leaves the canvas", () => {
    const { unmount } = render(<TriggerNodeBadge trigger={makeTrigger()} />, {
      wrapper: TooltipProvider,
    });
    act(() => useTriggerInspectorStore.getState().open("trg-1", "evt-9"));

    unmount();

    expect(useTriggerInspectorStore.getState().triggerId).toBeNull();
  });
});
