import { render, screen } from "@testing-library/react";
import TriggerSourceCell from "@/pages/SettingsPage/pages/TriggersPage/components/TriggerSourceCell";
import TriggerNodeBadge from "../TriggerNodeBadge";
import TriggerStateBadge from "../TriggerStateBadge";
import { makeTrigger } from "./fixtures";

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name, className }: { name: string; className?: string }) => (
    <svg data-testid={`icon-${name}`} className={className} />
  ),
}));
jest.mock("../hooks/use-trigger-action-runner", () => ({
  useTriggerActionRunner: () => ({
    run: jest.fn(),
    busyId: null,
    dialogs: null,
  }),
}));
jest.mock("../eventsDrawer", () => ({ __esModule: true, default: () => null }));
jest.mock("@/controllers/API/queries/triggers", () => ({
  useTriggerPollingInterval: () => 5000,
}));

it("labels GitHub webhooks as GitHub and Push with the GitHub icon", () => {
  render(
    <TriggerSourceCell
      trigger={makeTrigger({
        provider: "github",
        kind: "github.issue",
        config: { mechanism_id: "github.repository_webhook" },
      })}
    />,
  );
  expect(screen.getByText("GitHub")).toBeInTheDocument();
  expect(screen.getByText("Push")).toBeInTheDocument();
  expect(screen.getByTestId("icon-Github")).toBeInTheDocument();
});

// The node badge is icon only: its state is the button's name. The table badge shows it as text.
const expectStateLabel = (surface: string, label: string) =>
  surface === "node"
    ? expect(screen.getByTestId("trigger-node-badge")).toHaveAccessibleName(
        `Trigger state: ${label}. Show details.`,
      )
    : expect(screen.getByText(label)).toBeInTheDocument();

it.each(["node", "table"])(
  "shows a static attention badge for blocked configuration in the %s",
  (surface) => {
    const trigger = makeTrigger({
      state: "pending",
      reason: "config_invalid",
      allowed_actions: [],
      blocked_actions: {},
    });
    render(
      surface === "node" ? (
        <TriggerNodeBadge trigger={trigger} />
      ) : (
        <TriggerStateBadge state={trigger.state} reason={trigger.reason} />
      ),
    );
    expectStateLabel(surface, "Needs attention");
    expect(screen.getByTestId("icon-TriangleAlert")).not.toHaveClass(
      "motion-safe:animate-spin",
    );
    expect(screen.queryByTestId("icon-LoaderCircle")).not.toBeInTheDocument();
  },
);

it("keeps the spinner for setup that is actually pending", () => {
  render(
    <TriggerNodeBadge
      trigger={makeTrigger({ state: "pending", reason: "pending" })}
    />,
  );
  expect(screen.getByTestId("trigger-node-badge")).toHaveAccessibleName(
    "Trigger state: Pending. Show details.",
  );
  expect(screen.getByTestId("icon-LoaderCircle")).toHaveClass(
    "motion-safe:animate-spin",
  );
});
