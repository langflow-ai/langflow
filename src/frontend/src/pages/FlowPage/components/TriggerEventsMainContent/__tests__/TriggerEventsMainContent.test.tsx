import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { makeTrigger } from "@/components/core/triggers/__tests__/fixtures";
import { SidebarProvider } from "@/components/ui/sidebar";
import type { TriggerRead } from "@/controllers/API/queries/triggers";
import TriggerEventsMainContent from "../index";

const mockQuery = jest.fn();
const mockNodes = [{ id: "ScheduleTrigger-A" }];

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (select) => select({ currentFlowId: "flow-1" }),
}));
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (select) => select({ nodes: mockNodes }),
}));
jest.mock("@/controllers/API/queries/triggers", () => ({
  useTriggersQuery: () => mockQuery(),
}));
jest.mock("@/components/core/triggers/eventsDrawer/TriggerEventsPanel", () => ({
  __esModule: true,
  default: ({
    trigger,
    onExit,
  }: {
    trigger: TriggerRead;
    onExit: () => void;
  }) => (
    <div>
      {trigger.name}
      <button type="button" onClick={onExit}>
        Inspect on canvas
      </button>
    </div>
  ),
}));

const restored = makeTrigger({
  id: "a",
  name: "Restored schedule",
  node_id: "ScheduleTrigger-A",
  state: "paused",
  reason: "paused",
});
const removed = makeTrigger({
  id: "b",
  name: "Removed schedule",
  node_id: "ScheduleTrigger-B",
  state: "paused",
  reason: "node_removed",
});

beforeEach(() => {
  mockQuery.mockReset();
});

it("shows the restored node even when a removed trigger is newer", () => {
  mockQuery.mockReturnValue({ data: [removed, restored] });
  render(<TriggerEventsMainContent />, { wrapper: SidebarProvider });
  expect(screen.getByText(restored.name)).toBeInTheDocument();
  expect(screen.queryByText(removed.name)).toBeNull();
});

it("ignores a stale row for a node that left the canvas before the next poll", () => {
  mockQuery.mockReturnValue({ data: [{ ...removed, reason: null }] });
  render(<TriggerEventsMainContent />, { wrapper: SidebarProvider });
  expect(screen.getByTestId("trigger-events-no-triggers")).toBeInTheDocument();
});

it("shows an API-created trigger when there is no canvas match", () => {
  mockQuery.mockReturnValue({
    data: [removed, makeTrigger({ name: "API schedule", node_id: null })],
  });
  render(<TriggerEventsMainContent />, { wrapper: SidebarProvider });
  expect(screen.getByText("API schedule")).toBeInTheDocument();
});

it("offers a retry when the initial request fails", async () => {
  const user = userEvent.setup();
  const refetch = jest.fn();
  mockQuery.mockReturnValue({ isError: true, refetch });
  render(<TriggerEventsMainContent />, { wrapper: SidebarProvider });
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Couldn't load triggers.",
  );
  expect(screen.queryByTestId("trigger-events-no-triggers")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Retry" }));
  expect(refetch).toHaveBeenCalledTimes(1);
});

it("keeps showing cached events if a later poll fails", () => {
  mockQuery.mockReturnValue({ data: [restored], isError: true });
  render(<TriggerEventsMainContent />, { wrapper: SidebarProvider });
  expect(screen.getByText(restored.name)).toBeInTheDocument();
});

it("returns to the canvas when the panel opens a run", async () => {
  const user = userEvent.setup();
  const onSectionChange = jest.fn();
  mockQuery.mockReturnValue({ data: [restored] });
  render(
    <SidebarProvider activeSection="events" onSectionChange={onSectionChange}>
      <TriggerEventsMainContent />
    </SidebarProvider>,
  );

  await user.click(screen.getByRole("button", { name: "Inspect on canvas" }));

  expect(onSectionChange).toHaveBeenCalledWith("components");
});
