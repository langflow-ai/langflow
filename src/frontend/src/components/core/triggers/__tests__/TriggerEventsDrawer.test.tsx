import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { TriggerEventRead } from "@/controllers/API/queries/triggers";
import { axe } from "@/utils/a11y-test";
import TriggerEventsDrawer from "../eventsDrawer";
import { InRouter, makeEvent, makeTrigger } from "./fixtures";

let mockEvents: TriggerEventRead[] = [];
// What the server returns for each filter; it filters, the drawer does not.
let mockFiltered: Record<string, TriggerEventRead[]> = {};
const mockEventsQuery = jest.fn();
// The single-event route, for an event the drawer opens on that is not loaded.
const mockEventQuery = jest.fn();
const mockReplay = jest.fn();
const mockNavigate = jest.fn();
const mockFetchNextPage = jest.fn();
const mockRun = jest.fn();

jest.mock("@/pages/FlowPage/components/TraceComponent/TraceDetailView", () => ({
  TraceDetailView: ({ traceId }: { traceId: string }) => (
    <div data-testid="opened-trace">{traceId}</div>
  ),
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/controllers/API/queries/triggers", () => ({
  TRIGGER_EVENTS_PAGE_SIZE: 2,
  useTriggerEventsQuery: (
    triggerId: string,
    options?: { filter?: string; enabled?: boolean },
  ) => {
    mockEventsQuery(triggerId, options);
    const rows = options?.filter
      ? (mockFiltered[options.filter] ?? [])
      : mockEvents;
    return {
      data: options?.enabled === false ? undefined : rows.slice(0, 2),
      isLoading: false,
      isFetching: false,
      hasNextPage: true,
      isFetchingNextPage: false,
      fetchNextPage: mockFetchNextPage,
    };
  },
  useTriggerEventQuery: (
    triggerId: string,
    eventId: string | null,
    enabled: boolean,
  ) => mockEventQuery(triggerId, eventId, enabled),
  useTriggerQuery: () => ({ data: undefined }),
  useReplayTriggerEventMutation: () => ({
    mutateAsync: mockReplay,
    isPending: false,
  }),
}));
jest.mock("../hooks/use-trigger-action-runner", () => ({
  useTriggerActionRunner: () => ({
    run: mockRun,
    busyId: null,
    dialogs: null,
  }),
}));
jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => mockNavigate,
}));
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ setErrorData: jest.fn(), setSuccessData: jest.fn() }),
}));

/** The drawer opened from Settings, outside any flow. */
const InSettings = ({ children }: { children: ReactNode }) => (
  <MemoryRouter initialEntries={["/settings/triggers"]}>
    {children}
  </MemoryRouter>
);

/** The drawer opened from the trigger's node on its flow's canvas. */
const OnFlowCanvas = ({ children }: { children: ReactNode }) => (
  <MemoryRouter initialEntries={["/flow/flow-1/folder/project-1"]}>
    <Routes>
      <Route path="/flow/:id/folder/:folderId" element={children} />
    </Routes>
  </MemoryRouter>
);

const RUN_ID = "11111111-1111-4111-8111-111111111111";

const failed = makeEvent({
  id: "failed",
  state: "failed",
  attempt: 3,
  error: "job_failed",
  payload: { text: "Checkout page returns 500" },
});
const test = makeEvent({ id: "test", dedupe_key: "test:1", payload: {} });

describe("TriggerEventsDrawer", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockEventQuery.mockReturnValue({ data: undefined, isLoading: false });
    mockEvents = [failed, test];
    mockFiltered = { failed: [failed], tests: [test], replays: [] };
  });

  const open = (wrapper = InSettings, onOpenChange = jest.fn()) =>
    render(
      <TriggerEventsDrawer
        trigger={makeTrigger()}
        onOpenChange={onOpenChange}
      />,
      { wrapper },
    );

  it.each(["job_failed", "job_cancelled", "job_timed_out"])(
    "names the flow as what failed when execution ends with %s",
    async (error) => {
      mockEvents = [makeEvent({ id: "discord-event", state: "failed", error })];
      open();

      const row = screen.getByTestId("trigger-event-discord-event");
      const detail = screen.getByTestId("trigger-event-detail");
      for (const surface of [row, detail]) {
        expect(
          within(surface).getAllByTestId("trigger-event-state")[0],
        ).toHaveTextContent("Flow: Failed");
      }
      // A row in the ledger is the receipt; no badge or note repeats it.
      expect(screen.queryByText("Received")).toBeNull();
      // Lineage appears only for a replay or an event that has replays.
      expect(screen.queryByTestId("trigger-event-lineage")).toBeNull();
      expect(
        screen.getByTestId("trigger-events-filter-failed"),
      ).toHaveTextContent("Needs attention");
      expect(await axe(document.body)).toHaveNoViolations();
    },
  );

  it.each([
    ["failed", "connection_not_authorized", "Processing: Failed"],
    ["pending", "submit_failed:TimeoutError", "Processing: Queued"],
    ["dead", "submit_failed:TimeoutError", "Processing: Dead-lettered"],
    ["completed", null, "Processing: Completed"],
    ["skipped", "sender_not_allowed", "Processing: Skipped"],
  ] as const)(
    "shows the processing status when processing is %s without a flow job",
    (state, error, status) => {
      mockEvents = [makeEvent({ state, error, job_id: null })];
      open();

      const detail = screen.getByTestId("trigger-event-detail");
      expect(
        within(detail).getAllByTestId("trigger-event-state")[0],
      ).toHaveTextContent(status);
      expect(detail).not.toHaveTextContent("Flow: Completed");
      expect(detail).not.toHaveTextContent("Flow: Failed");
    },
  );

  it("shows a dispatched job as submitted without claiming execution has started", () => {
    mockEvents = [makeEvent({ state: "dispatched" })];
    open();

    expect(
      within(screen.getByTestId("trigger-event-detail")).getAllByTestId(
        "trigger-event-state",
      )[0],
    ).toHaveTextContent("Flow: Submitted");
  });

  it("shows an unknown processing error with its code", () => {
    mockEvents = [
      makeEvent({ state: "failed", error: "unexpected_error", job_id: null }),
    ];
    open();

    const detail = screen.getByTestId("trigger-event-detail");
    expect(detail).toHaveTextContent("Event processing did not complete.");
    expect(detail).toHaveTextContent("unexpected_error");
    expect(detail).not.toHaveTextContent("The event failed.");
  });

  it("shows the newest event's normalized payload and mapped error", () => {
    open();
    const detail = screen.getByTestId("trigger-event-detail");

    expect(
      within(detail).getByTestId("trigger-event-payload"),
    ).toHaveTextContent("Checkout page returns 500");
    expect(
      within(detail).getByText("The run didn't complete."),
    ).toBeInTheDocument();
    expect(within(detail).getByText("3 of 3")).toBeInTheDocument();
  });

  it("resets the payload tree when selecting a different event", async () => {
    const user = userEvent.setup();
    mockEvents = [
      makeEvent({ id: "first", payload: { data: { text: "First payload" } } }),
      makeEvent({
        id: "second",
        payload: { data: { text: "Second payload" } },
      }),
    ];
    open();
    await user.click(screen.getByText("data", { exact: true }));
    expect(await screen.findByText('\"First payload\"')).toBeInTheDocument();

    await user.click(screen.getByTestId("trigger-event-second"));

    const payload = screen.getByTestId("trigger-event-payload");
    expect(within(payload).queryByText('\"First payload\"')).toBeNull();
    expect(within(payload).queryByText('\"Second payload\"')).toBeNull();
    await user.click(within(payload).getByText("data", { exact: true }));
    expect(
      await within(payload).findByText('\"Second payload\"'),
    ).toBeInTheDocument();
  });

  it("shows the safe run failure detail beside its error code", () => {
    mockEvents = [
      makeEvent({
        state: "failed",
        error: "job_failed",
        error_detail: "Use a WhatsApp inbound message event.",
      }),
    ];
    open();

    expect(screen.getByTestId("trigger-event-detail")).toHaveTextContent(
      "Use a WhatsApp inbound message event.",
    );
    expect(screen.getByTestId("trigger-event-detail")).toHaveTextContent(
      "job_failed",
    );
  });

  it("shows a failed delivery separately from the completed flow run", () => {
    mockEvents = [
      makeEvent({
        payload: {
          provider: "whatsapp",
          data: {
            event: "status",
            status: "failed",
            delivery_error:
              "The message could not be delivered to this recipient.",
            delivery_error_code: 131026,
          },
        },
      }),
    ];
    open();

    const detail = screen.getByTestId("trigger-event-detail");
    expect(
      within(detail).getByTestId("trigger-event-delivery-error"),
    ).toHaveTextContent(
      "The message could not be delivered to this recipient.",
    );
    expect(
      within(detail).getAllByTestId("trigger-event-state")[0],
    ).toHaveTextContent("Completed");
  });

  it("shows a skipped sender without offering a replay that bypasses its filter", async () => {
    mockEvents = [
      makeEvent({
        state: "skipped",
        error: "sender_not_allowed",
        job_id: null,
        payload: { provider: "whatsapp", data: { event: "message" } },
      }),
    ];
    open();

    const detail = screen.getByTestId("trigger-event-detail");
    expect(
      within(detail).getAllByTestId("trigger-event-state")[0],
    ).toHaveTextContent("Skipped");
    expect(detail).toHaveTextContent(
      "The sender is not in Allowed Sender Numbers.",
    );
    const replay = screen.getByTestId("trigger-event-replay");
    expect(replay).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(replay);
    expect(screen.queryByTestId("trigger-replay-dialog")).toBeNull();
  });

  it("filters skipped senders across the server's event history", async () => {
    mockFiltered.skipped = [
      makeEvent({
        id: "skipped",
        state: "skipped",
        error: "sender_not_allowed",
      }),
    ];
    open();

    await userEvent.click(screen.getByTestId("trigger-events-filter-skipped"));

    expect(mockEventsQuery).toHaveBeenLastCalledWith("trg-1", {
      filter: "skipped",
      enabled: true,
    });
    expect(screen.getByTestId("trigger-event-skipped")).toHaveTextContent(
      "Skipped",
    );
    expect(screen.queryByTestId("trigger-event-failed")).toBeNull();
  });

  it("renders failure details as text and preserves accessible replay guidance", async () => {
    mockEvents = [
      makeEvent({
        error_detail: '<img src=x onerror="alert(1)">',
        error: "job_failed",
        state: "failed",
      }),
    ];
    open();

    expect(screen.getByTestId("trigger-event-detail")).toHaveTextContent(
      '<img src=x onerror="alert(1)">',
    );
    expect(
      screen.getByTestId("trigger-event-detail").querySelector("img"),
    ).toBeNull();
    expect(await axe(document.body)).toHaveNoViolations();
  });

  it.each([
    [
      "connection_unusable",
      "This trigger's connection was revoked or has expired. Reconnect it, then resume the trigger.",
      "The connection doesn't allow background runs.",
    ],
    [
      "connection_not_authorized",
      "The connection doesn't allow background runs.",
      "This trigger's connection was revoked or has expired. Reconnect it, then resume the trigger.",
    ],
  ])("explains a failed event with %s", (error, message, unrelatedMessage) => {
    mockEvents = [makeEvent({ state: "failed", error, job_id: null })];

    open();

    const detail = screen.getByTestId("trigger-event-detail");
    expect(within(detail).getByText(message)).toBeInTheDocument();
    expect(within(detail).getByText(error)).toBeInTheDocument();
    expect(within(detail).queryByText(unrelatedMessage)).toBeNull();
  });

  it("filters to tests and names an event without text by its origin", async () => {
    open();
    await userEvent.click(screen.getByTestId("trigger-event-failed"));
    await userEvent.click(screen.getByTestId("trigger-events-filter-tests"));

    expect(mockEventsQuery).toHaveBeenLastCalledWith("trg-1", {
      filter: "tests",
      enabled: true,
    });
    expect(screen.queryByTestId("trigger-event-failed")).toBeNull();
    expect(screen.getByTestId("trigger-event-test")).toHaveTextContent(
      "Test (synthetic)",
    );
    expect(screen.getByTestId("trigger-events-filter-tests")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByTestId("trigger-event-payload")).toHaveTextContent("{}");
  });

  it("confirms a replay, posts it, and does not imply the original re-ran", async () => {
    mockReplay.mockResolvedValue(
      makeEvent({ id: "new", replay_of_event_id: "failed" }),
    );
    open();

    await userEvent.click(screen.getByTestId("trigger-event-replay"));
    expect(screen.getByTestId("trigger-replay-dialog")).toHaveTextContent(
      "The original event keeps its result.",
    );
    await userEvent.click(screen.getByTestId("trigger-replay-confirm"));

    expect(mockReplay).toHaveBeenCalledWith({
      triggerId: "trg-1",
      eventId: "failed",
    });
  });

  it("keeps replay visible but inert when the server blocks it", async () => {
    render(
      <TriggerEventsDrawer
        trigger={makeTrigger({
          allowed_actions: [],
          blocked_actions: { replay: "paused" },
        })}
        onOpenChange={jest.fn()}
      />,
      { wrapper: InSettings },
    );
    const replay = screen.getByTestId("trigger-event-replay");

    expect(replay).toHaveAttribute("aria-disabled", "true");
    expect(replay).toHaveAccessibleDescription("Resume the trigger first.");
    await userEvent.click(replay);
    expect(screen.queryByTestId("trigger-replay-dialog")).toBeNull();
  });

  it("keeps Open flow reachable and says why when the event never started a run", async () => {
    mockEvents = [
      makeEvent({
        id: "no-run",
        state: "failed",
        job_id: null,
        error: "connection_not_authorized",
      }),
    ];
    open();
    const openRun = screen.getByTestId("trigger-event-open-run");

    expect(openRun).not.toBeDisabled();
    expect(openRun).toHaveAttribute("aria-disabled", "true");
    expect(openRun).toHaveAccessibleDescription(
      "This event ended before a run was started, so there is no run to open.",
    );
    openRun.focus();
    expect(openRun).toHaveFocus();
    await userEvent.click(openRun);
    expect(screen.queryByTestId("trigger-run-dialog")).toBeNull();
    expect(await axe(document.body)).toHaveNoViolations();
  });

  it("offers a test event when the trigger has no events yet", async () => {
    mockEvents = [];
    open();

    expect(screen.getByTestId("trigger-events-empty")).toHaveTextContent(
      "No events yet.",
    );
    await userEvent.click(screen.getByTestId("trigger-events-send-test"));

    expect(mockRun).toHaveBeenCalledWith(
      expect.objectContaining({ id: "trg-1" }),
      "test",
    );
    expect(await axe(document.body)).toHaveNoViolations();
  });

  it("tags a test event only when its title does not already say so", () => {
    mockEvents = [
      makeEvent({ id: "plain", dedupe_key: "test:1", payload: {} }),
      makeEvent({
        id: "texted",
        dedupe_key: "test:2",
        payload: { text: "Order shipped" },
      }),
    ];
    open();

    const plain = screen.getByTestId("trigger-event-plain");
    expect(plain).toHaveTextContent("Test (synthetic)");
    expect(
      within(plain).getAllByText("Test (synthetic)", { exact: true }),
    ).toHaveLength(1);
    const texted = screen.getByTestId("trigger-event-texted");
    expect(texted).toHaveTextContent("Order shipped");
    expect(
      within(texted).getByText("Test (synthetic)", { exact: true }),
    ).toBeInTheDocument();
  });

  it("opens the event's run pinned on its flow's canvas from Settings", async () => {
    mockEvents = [makeEvent({ id: "done", job_id: RUN_ID })];
    const onOpenChange = jest.fn();
    open(InSettings, onOpenChange);
    const inspect = screen.getByRole("button", {
      name: /^inspect on canvas$/i,
    });
    expect(await axe(document.body)).toHaveNoViolations();

    await userEvent.click(inspect);

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mockNavigate).toHaveBeenCalledTimes(1);
    expect(mockNavigate).toHaveBeenCalledWith(`/flow/flow-1?run=${RUN_ID}`);
    expect(screen.queryByTestId("trigger-run-dialog")).toBeNull();
  });

  it("pins the event's run on the open canvas without leaving the flow", async () => {
    mockEvents = [makeEvent({ id: "done", job_id: RUN_ID })];
    const onOpenChange = jest.fn();
    open(OnFlowCanvas, onOpenChange);

    await userEvent.click(screen.getByTestId("trigger-event-inspect-run"));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    // Only the query changes, so the canvas route and its folder stay.
    expect(mockNavigate).toHaveBeenCalledWith({ search: `?run=${RUN_ID}` });
  });

  it("keeps Inspect on canvas reachable and says why when the event never started a run", async () => {
    mockEvents = [makeEvent({ id: "queued", state: "pending", job_id: null })];
    const onOpenChange = jest.fn();
    open(InSettings, onOpenChange);
    const inspect = screen.getByTestId("trigger-event-inspect-run");

    expect(inspect).toHaveAttribute("aria-disabled", "true");
    expect(inspect).toHaveAccessibleDescription(
      "No run has started for this event yet.",
    );
    await userEvent.click(inspect);
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it("waits for a running event's run to end before Inspect on canvas opens it", async () => {
    mockEvents = [
      makeEvent({ id: "running", state: "dispatched", job_id: RUN_ID }),
    ];
    const onOpenChange = jest.fn();
    const { rerender } = open(InSettings, onOpenChange);
    const inspect = screen.getByTestId("trigger-event-inspect-run");

    expect(inspect).toHaveAttribute("aria-disabled", "true");
    expect(inspect).toHaveAccessibleDescription(
      "This run is still in progress.",
    );
    // Open flow still opens the dialog that says the run is in progress.
    expect(screen.getByTestId("trigger-event-open-run")).not.toHaveAttribute(
      "aria-disabled",
    );
    await userEvent.click(inspect);
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(mockNavigate).not.toHaveBeenCalled();

    // The drawer polls its events, so the button turns on when the run ends.
    mockEvents = [
      makeEvent({ id: "running", state: "completed", job_id: RUN_ID }),
    ];
    rerender(
      <TriggerEventsDrawer
        trigger={makeTrigger()}
        onOpenChange={onOpenChange}
      />,
    );
    const ready = screen.getByTestId("trigger-event-inspect-run");
    expect(ready).not.toHaveAttribute("aria-disabled");
    await userEvent.click(ready);
    expect(mockNavigate).toHaveBeenCalledWith(`/flow/flow-1?run=${RUN_ID}`);
  });

  it("shows lineage from a replay back to its original", async () => {
    mockEvents = [makeEvent({ id: "r", replay_of_event_id: "failed" }), failed];
    open();

    expect(screen.getByTestId("trigger-event-lineage")).toHaveTextContent(
      "Replay of",
    );
  });

  it("offers older events only when the server returned an extra row", () => {
    mockEvents = [failed, test, makeEvent({ id: "third" })];
    open();

    expect(screen.queryByTestId("trigger-event-third")).toBeNull();
    expect(screen.getByTestId("trigger-events-load-more")).toBeInTheDocument();
  });

  it("lists a failure older than every loaded event, instead of saying none match", async () => {
    const olderFailure = makeEvent({
      id: "older-failure",
      state: "failed",
      payload: { text: "From an hour ago" },
    });
    mockEvents = [test];
    mockFiltered = { failed: [olderFailure] };
    open();

    await userEvent.click(screen.getByTestId("trigger-events-filter-failed"));

    expect(screen.queryByTestId("trigger-events-empty")).toBeNull();
    expect(screen.getByTestId("trigger-event-older-failure")).toHaveTextContent(
      "From an hour ago",
    );
    expect(screen.getByTestId("trigger-event-detail")).toHaveTextContent(
      "From an hour ago",
    );
  });

  it("follows lineage between older filtered events without losing the filter", async () => {
    const parent = makeEvent({
      id: "older-parent",
      state: "failed",
      payload: { text: "Older original" },
    });
    const child = makeEvent({
      id: "older-child",
      state: "failed",
      replay_of_event_id: parent.id,
      payload: { text: "Older replay" },
    });
    mockEvents = [test];
    mockFiltered = { failed: [parent, child] };
    open();

    await userEvent.click(screen.getByTestId("trigger-events-filter-failed"));
    await userEvent.click(
      within(screen.getByTestId("trigger-event-lineage")).getByRole("button", {
        name: "View",
      }),
    );

    expect(screen.getByTestId("trigger-event-payload")).toHaveTextContent(
      "Older replay",
    );
    expect(screen.getByTestId("trigger-events-filter-failed")).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    await userEvent.click(
      within(screen.getByTestId("trigger-event-lineage")).getByRole("button"),
    );

    expect(screen.getByTestId("trigger-event-payload")).toHaveTextContent(
      "Older original",
    );
  });

  it("switches to all events when a lineage target is outside the filter", async () => {
    const child = makeEvent({
      id: "replay",
      replay_of_event_id: failed.id,
      payload: { text: "Replay payload" },
    });
    mockEvents = [child, failed];
    mockFiltered = { replays: [child] };
    open();

    await userEvent.click(screen.getByTestId("trigger-events-filter-replays"));
    await userEvent.click(
      within(screen.getByTestId("trigger-event-lineage")).getByRole("button"),
    );

    expect(screen.getByTestId("trigger-event-payload")).toHaveTextContent(
      "Checkout page returns 500",
    );
    expect(screen.getByTestId("trigger-events-filter-all")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("says no events match only when the server found none", async () => {
    mockFiltered = { replays: [] };
    open();

    await userEvent.click(screen.getByTestId("trigger-events-filter-replays"));

    expect(screen.getByTestId("trigger-events-empty")).toHaveTextContent(
      "No events match this filter.",
    );
  });

  it("pages through older matches of a filter", async () => {
    open();
    await userEvent.click(screen.getByTestId("trigger-events-filter-failed"));
    await userEvent.click(screen.getByTestId("trigger-events-load-more"));
    expect(mockFetchNextPage).toHaveBeenCalled();
  });

  it("opens the selected event's trace", async () => {
    open();
    await userEvent.click(screen.getByTestId("trigger-event-open-run"));
    expect(await screen.findByTestId("opened-trace")).toHaveTextContent(
      "job-1",
    );
    expect(mockNavigate).not.toHaveBeenCalled();
    expect(await axe(document.body)).toHaveNoViolations();
  });

  it("says a running event's run is in progress instead of loading a trace that does not exist yet", async () => {
    mockEvents = [makeEvent({ id: "running", state: "dispatched" })];
    open();

    await userEvent.click(screen.getByTestId("trigger-event-open-run"));

    expect(screen.getByTestId("trigger-run-in-progress")).toHaveTextContent(
      "This run is still in progress.",
    );
    expect(screen.queryByTestId("opened-trace")).not.toBeInTheDocument();
    expect(await axe(document.body)).toHaveNoViolations();
  });

  it("tags a synthetic test so it is not mistaken for a real event", () => {
    mockEvents = [test];
    open();

    expect(screen.getByTestId("trigger-event-test")).toHaveTextContent(
      "Test (synthetic)",
    );
  });

  it("opens on a captured sample and tags it in the list and the detail", async () => {
    const sample = makeEvent({
      id: "captured",
      payload: { text: "Order 42 shipped" },
    });
    mockEvents = [failed, sample];
    render(
      <TriggerEventsDrawer
        trigger={makeTrigger({ sample_event_id: "captured" })}
        initialEventId="captured"
        onOpenChange={jest.fn()}
      />,
      { wrapper: InRouter },
    );

    const detail = screen.getByTestId("trigger-event-detail");
    expect(detail).toHaveTextContent("Order 42 shipped");
    expect(
      within(detail).getByTestId("trigger-event-sample"),
    ).toHaveTextContent("Sample");
    const row = screen.getByTestId("trigger-event-captured");
    expect(row).toHaveAttribute("aria-current", "true");
    expect(within(row).getByTestId("trigger-event-sample")).toBeInTheDocument();
    expect(
      within(screen.getByTestId("trigger-event-failed")).queryByTestId(
        "trigger-event-sample",
      ),
    ).toBeNull();
    // Already on the loaded page, so it is not fetched again.
    expect(mockEventQuery).toHaveBeenLastCalledWith("trg-1", "captured", false);
    expect(await axe(document.body)).toHaveNoViolations();
  });

  it("fetches a sample older than the loaded page instead of showing the newest", () => {
    const older = makeEvent({
      id: "older",
      payload: { text: "From last week" },
    });
    mockEventQuery.mockReturnValue({ data: older, isLoading: false });
    render(
      <TriggerEventsDrawer
        trigger={makeTrigger({ sample_event_id: "older" })}
        initialEventId="older"
        onOpenChange={jest.fn()}
      />,
      { wrapper: InRouter },
    );

    expect(mockEventQuery).toHaveBeenCalledWith("trg-1", "older", true);
    expect(screen.getByTestId("trigger-event-detail")).toHaveTextContent(
      "From last week",
    );
  });

  it("waits for that sample rather than flash the newest event", () => {
    mockEventQuery.mockReturnValue({ data: undefined, isLoading: true });
    render(
      <TriggerEventsDrawer
        trigger={makeTrigger({ sample_event_id: "older" })}
        initialEventId="older"
        onOpenChange={jest.fn()}
      />,
      { wrapper: InRouter },
    );

    expect(screen.queryByTestId("trigger-event-detail")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("Loading events…");
  });

  it("falls back to the newest event when the sample is gone", () => {
    mockEventQuery.mockReturnValue({ data: undefined, isLoading: false });
    render(
      <TriggerEventsDrawer
        trigger={makeTrigger({ sample_event_id: "purged" })}
        initialEventId="purged"
        onOpenChange={jest.fn()}
      />,
      { wrapper: InRouter },
    );

    expect(screen.getByTestId("trigger-event-failed")).toHaveAttribute(
      "aria-current",
      "true",
    );
  });

  it("says a sample-only event did not run the flow", () => {
    mockEvents = [
      makeEvent({
        id: "kept",
        state: "skipped",
        error: "sample_only",
        job_id: null,
      }),
    ];
    open();

    expect(screen.getByTestId("trigger-event-detail")).toHaveTextContent(
      "Saved as a sample. The flow didn't run.",
    );
  });

  it("shows the finished trace once the polled event leaves the running state", async () => {
    mockEvents = [makeEvent({ id: "running", state: "dispatched" })];
    const { rerender } = open();
    await userEvent.click(screen.getByTestId("trigger-event-open-run"));
    expect(screen.getByTestId("trigger-run-in-progress")).toBeInTheDocument();

    mockEvents = [makeEvent({ id: "running", state: "completed" })];
    rerender(
      <TriggerEventsDrawer trigger={makeTrigger()} onOpenChange={jest.fn()} />,
    );

    expect(await screen.findByTestId("opened-trace")).toHaveTextContent(
      "job-1",
    );
    expect(
      screen.queryByTestId("trigger-run-in-progress"),
    ).not.toBeInTheDocument();
  });
});
