import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import WebhookSigningToggle from "../WebhookSigningToggle";

let mockAllowed = true;
let mockNodes: unknown[] = [];
jest.mock("@/stores/typesStore", () => ({
  useTypesStore: (select) =>
    select({
      data: { triggers: mockAllowed ? { InboundWebhookTrigger: {} } : {} },
    }),
}));
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (select) => select({ nodes: mockNodes }),
}));

const props = {
  id: "signing",
  nodeId: "wh",
  disabled: false,
  editNode: false,
  handleOnNewValue: jest.fn(),
  value: false,
};

beforeEach(() => {
  jest.clearAllMocks();
  mockAllowed = true;
  mockNodes = [];
});

it("opts into signing when the catalog allows the trigger", async () => {
  const user = userEvent.setup();
  render(<WebhookSigningToggle {...props} />);
  await user.click(screen.getByRole("switch"));
  expect(props.handleOnNewValue).toHaveBeenCalledWith({ value: true });
});

it("keeps signing off when the trigger is unavailable", () => {
  mockAllowed = false;
  render(<WebhookSigningToggle {...props} />);
  expect(screen.queryByRole("switch")).toBeNull();
  expect(screen.getByText("Signed requests are unavailable.")).toBeVisible();
});

it("explains why signing is unavailable beside an existing trigger", () => {
  mockNodes = [
    { id: "note", type: "noteNode" },
    {
      id: "schedule",
      data: { node: { metadata: { trigger_kind: "schedule" } } },
    },
  ];
  render(<WebhookSigningToggle {...props} />);
  expect(screen.queryByRole("switch")).toBeNull();
  expect(screen.getByText(/This flow already has a trigger/)).toBeVisible();
});

it("allows turning off an existing signed trigger even if policy changed", async () => {
  const user = userEvent.setup();
  mockAllowed = false;
  mockNodes = [{ id: "wh", data: { type: "Webhook" } }];
  render(<WebhookSigningToggle {...props} value />);
  await user.click(screen.getByRole("switch"));
  expect(props.handleOnNewValue).toHaveBeenCalledWith({ value: false });
});

it("hides the control with its parameter", () => {
  render(<WebhookSigningToggle {...props} showParameter={false} />);
  expect(screen.queryByRole("switch")).toBeNull();
});
