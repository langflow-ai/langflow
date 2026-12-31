import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ConnectionRead } from "@/controllers/API/queries/connections";
import type { TriggerRead } from "@/controllers/API/queries/triggers";
import * as flags from "@/customization/feature-flags";
import useTriggerEventsStore from "@/stores/triggerEventsStore";
import { useTriggerInspectorStore } from "@/stores/triggerInspectorStore";
import TriggerNodeControls from "../TriggerNodeControls";
import { makeTrigger } from "./fixtures";

let mockTrigger: TriggerRead | undefined;
let mockConnections: Partial<ConnectionRead>[] = [];
const mockEnable = jest.fn();
const mockDisable = jest.fn();
const mockUpdateConnection = jest.fn();
const mockStartCapture = jest.fn();

jest.mock("../hooks/use-node-trigger", () => ({
  useNodeTrigger: () => ({ trigger: mockTrigger, isLoading: false }),
}));
jest.mock("@/controllers/API/queries/triggers", () => ({
  useTriggerIngressQuery: () => ({
    data: {
      ingress_url: "https://example.com/trigger",
      has_signing_secret: true,
    },
  }),
  useRotateSigningSecretMutation: () => ({ reset: jest.fn() }),
  useEnableTriggerMutation: () => ({
    mutateAsync: mockEnable,
    isPending: false,
  }),
  useDisableTriggerMutation: () => ({
    mutateAsync: mockDisable,
    isPending: false,
  }),
  useStartTriggerCaptureMutation: () => ({
    mutateAsync: mockStartCapture,
    isPending: false,
  }),
  useCancelTriggerCaptureMutation: () => ({
    mutateAsync: jest.fn(),
    isPending: false,
  }),
}));
jest.mock("@/controllers/API/queries/connections", () => ({
  useGetConnections: () => ({ data: mockConnections }),
  useUpdateConnectionMutation: () => ({
    mutateAsync: mockUpdateConnection,
    isPending: false,
  }),
}));
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ setErrorData: jest.fn() }),
}));

const connection = (allow: boolean) => ({
  id: "conn-1",
  display_name: "Eng Slack bot",
  allow_non_interactive: allow,
});

describe("TriggerNodeControls", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockConnections = [];
    useTriggerInspectorStore.getState().close();
    useTriggerEventsStore.getState().clearOpenRequest();
  });

  it("asks for a save before the trigger row exists", () => {
    mockTrigger = undefined;
    render(<TriggerNodeControls nodeId="n1" />);

    expect(screen.getByTestId("trigger-node-unsaved")).toHaveTextContent(
      "Save the flow to create this trigger.",
    );
  });

  it("explains why a legacy canvas cannot be enabled", async () => {
    mockTrigger = makeTrigger({
      state: "pending",
      allowed_actions: ["delete"],
      blocked_actions: { resume: "multiple_triggers" },
    });
    render(<TriggerNodeControls nodeId="n1" />);
    const enabled = screen.getByRole("switch", { name: "Enabled" });
    expect(enabled).toHaveAttribute("aria-disabled", "true");
    expect(enabled).toHaveAccessibleDescription(
      "A flow can have only one trigger. Remove the extra triggers and try again.",
    );
    await userEvent.click(enabled);
    expect(mockEnable).not.toHaveBeenCalled();
  });

  it("holds Enabled until background runs are allowed, and says why", async () => {
    mockTrigger = makeTrigger({
      state: "pending",
      reason: "pending",
      allowed_actions: ["pause", "resume", "delete"],
    });
    mockConnections = [connection(false)];
    render(<TriggerNodeControls nodeId="n1" />);
    const enabled = screen.getByRole("switch", { name: "Enabled" });

    expect(enabled).toHaveAttribute("aria-disabled", "true");
    expect(enabled).toHaveAccessibleDescription("Allow background runs first.");
    await userEvent.click(enabled);
    expect(mockEnable).not.toHaveBeenCalled();
  });

  it("grants consent only when the user turns it on, never as a side effect", async () => {
    mockTrigger = makeTrigger({
      state: "pending",
      allowed_actions: ["resume"],
    });
    mockConnections = [connection(false)];
    render(<TriggerNodeControls nodeId="n1" />);

    expect(mockUpdateConnection).not.toHaveBeenCalled();
    await userEvent.click(
      screen.getByRole("switch", { name: "Allow background runs" }),
    );
    expect(mockUpdateConnection).toHaveBeenCalledWith({
      id: "conn-1",
      patch: { allow_non_interactive: true },
    });
  });

  it("enables a pending trigger once consent is in place", async () => {
    mockTrigger = makeTrigger({
      state: "pending",
      allowed_actions: ["pause", "resume"],
    });
    mockConnections = [connection(true)];
    mockEnable.mockResolvedValue({});
    render(<TriggerNodeControls nodeId="n1" />);

    await userEvent.click(screen.getByRole("switch", { name: "Enabled" }));
    expect(mockEnable).toHaveBeenCalledWith("trg-1");
  });

  it("pauses an active trigger", async () => {
    mockTrigger = makeTrigger();
    mockConnections = [connection(true)];
    mockDisable.mockResolvedValue({});
    render(<TriggerNodeControls nodeId="n1" />);
    const enabled = screen.getByRole("switch", { name: "Enabled" });

    expect(enabled).toBeChecked();
    await userEvent.click(enabled);
    expect(mockDisable).toHaveBeenCalledWith("trg-1");
  });

  it("offers WhatsApp Resume directly after background consent instead of an Enabled toggle", async () => {
    mockTrigger = makeTrigger({
      provider: "whatsapp",
      state: "pending",
      reason: "ready_to_resume",
      allowed_actions: ["resume"],
    });
    mockConnections = [connection(true)];
    mockEnable.mockResolvedValue({});
    render(<TriggerNodeControls nodeId="n1" />);

    expect(screen.queryByRole("switch", { name: "Enabled" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(mockEnable).toHaveBeenCalledWith("trg-1");
  });

  it("keeps WhatsApp Resume blocked until background consent is granted", async () => {
    mockTrigger = makeTrigger({
      provider: "whatsapp",
      state: "pending",
      reason: "ready_to_resume",
      allowed_actions: ["resume"],
    });
    mockConnections = [connection(false)];
    render(<TriggerNodeControls nodeId="n1" />);
    const resume = screen.getByRole("button", { name: "Resume" });

    expect(resume).toHaveAccessibleDescription("Allow background runs first.");
    await userEvent.click(resume);
    expect(mockEnable).not.toHaveBeenCalled();
  });

  it("preserves the canvas Pause action for an active WhatsApp trigger", async () => {
    mockTrigger = makeTrigger({ provider: "whatsapp" });
    mockConnections = [connection(true)];
    mockDisable.mockResolvedValue({});
    render(<TriggerNodeControls nodeId="n1" />);

    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(mockDisable).toHaveBeenCalledWith("trg-1");
  });

  it("offers Resume again when the server permits retry after a WhatsApp refusal", async () => {
    mockTrigger = makeTrigger({
      provider: "whatsapp",
      state: "error",
      reason: "error",
      allowed_actions: ["pause", "resume"],
    });
    mockConnections = [connection(true)];
    mockEnable.mockResolvedValue({});
    render(<TriggerNodeControls nodeId="n1" />);

    await userEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(mockEnable).toHaveBeenCalledWith("trg-1");
  });

  it("tells a non-owner who can grant consent instead of offering the switch", () => {
    mockTrigger = makeTrigger();
    mockConnections = [];
    render(<TriggerNodeControls nodeId="n1" />);

    expect(
      screen.getByText(
        "Only the connection's owner can allow background runs.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("switch", { name: "Allow background runs" }),
    ).toBeNull();
  });

  it("shows the server's reason when the toggle is blocked", () => {
    mockTrigger = makeTrigger({
      allowed_actions: [],
      blocked_actions: { pause: "insufficient_permission" },
    });
    mockConnections = [connection(true)];
    render(<TriggerNodeControls nodeId="n1" />);

    expect(
      screen.getByRole("switch", { name: "Enabled" }),
    ).toHaveAccessibleDescription(
      "You don't have permission to do this on this flow.",
    );
  });

  it("distinguishes the signed Inbound Webhook URL from the flow webhook", () => {
    mockTrigger = makeTrigger({
      kind: "inbound_webhook",
      connection_id: null,
      provider: null,
      allowed_actions: ["listen", "pause", "test", "rotate_secret"],
    });
    render(<TriggerNodeControls nodeId="n1" />);

    expect(
      screen.getByText(/Send signed requests to this URL/),
    ).toHaveTextContent(
      "Send signed requests to this URL. Use the signing secret to sign the request body.",
    );
    expect(screen.getByLabelText("Endpoint URL")).toHaveValue(
      "https://example.com/trigger",
    );
  });

  it("opens the drawer on the newest event when the new sidebar is off", async () => {
    const user = userEvent.setup();
    const sidebarFlags: { ENABLE_NEW_SIDEBAR: boolean } = flags;
    const flag = jest.replaceProperty(
      sidebarFlags,
      "ENABLE_NEW_SIDEBAR",
      false,
    );
    try {
      mockTrigger = makeTrigger({ sample_event_id: "evt-9" });
      mockConnections = [connection(true)];
      render(<TriggerNodeControls nodeId="n1" />);

      await user.click(screen.getByRole("button", { name: "View Events" }));

      expect(useTriggerInspectorStore.getState()).toMatchObject({
        triggerId: "trg-1",
        eventId: null,
      });
      expect(useTriggerEventsStore.getState().openRequested).toBe(false);
    } finally {
      flag.restore();
    }
  });

  it("explains automatic delivery and opens the event history from the node", async () => {
    mockTrigger = makeTrigger({
      allowed_actions: ["pause", "test", "listen", "delete"],
      sample_event_id: "evt-9",
    });
    mockConnections = [connection(true)];
    render(<TriggerNodeControls nodeId="n1" />);

    expect(screen.queryByText(/Send signed requests to this URL/)).toBeNull();
    expect(screen.getByText(/runs the flow automatically/)).toHaveTextContent(
      "Open the status badge to sample the next real event.",
    );
    expect(
      screen.queryByRole("button", {
        name: /listen for test event|view sample/i,
      }),
    ).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "View Events" }));
    expect(useTriggerEventsStore.getState().openRequested).toBe(true);
    expect(useTriggerInspectorStore.getState().triggerId).toBeNull();
    expect(mockStartCapture).not.toHaveBeenCalled();
  });

  it("explains sample capture on a paused trigger and leaves Enabled off", () => {
    mockTrigger = makeTrigger({
      state: "paused",
      reason: "paused",
      allowed_actions: ["resume", "test", "listen", "delete"],
    });
    mockConnections = [connection(true)];
    render(<TriggerNodeControls nodeId="n1" />);

    expect(screen.getByRole("switch", { name: "Enabled" })).not.toBeChecked();
    expect(screen.getByTestId("trigger-listen")).toHaveTextContent(
      "Open the status badge to sample the next real event without running the flow.",
    );
    expect(
      screen.queryByRole("button", { name: "Listen for test event" }),
    ).toBeNull();
  });

  it("keeps Enabled off while a trigger is on only for a sample, and turning it on enables it", async () => {
    mockTrigger = makeTrigger({
      state: "active",
      reason: "listening_for_sample",
      allowed_actions: ["resume", "test", "stop_listening", "delete"],
      capture: {
        id: "cap-1",
        trigger_id: "trg-1",
        mode: "sample_only",
        state: "listening",
        started_at: new Date(Date.now() - 60_000).toISOString(),
        expires_at: new Date(Date.now() + 540_000).toISOString(),
        ended_at: null,
        event_id: null,
        end_reason: null,
        started_by_user_id: null,
      },
    });
    mockConnections = [connection(true)];
    mockEnable.mockResolvedValue({});
    render(<TriggerNodeControls nodeId="n1" />);
    const enabled = screen.getByRole("switch", { name: "Enabled" });

    expect(enabled).not.toBeChecked();
    expect(screen.getByTestId("trigger-listen-status")).toHaveTextContent(
      "The flow won't run. The event is kept as a sample.",
    );
    await userEvent.click(enabled);
    expect(mockEnable).toHaveBeenCalledWith("trg-1");
    expect(mockDisable).not.toHaveBeenCalled();
  });

  it("has no Listen control for a trigger that cannot listen", () => {
    mockTrigger = makeTrigger({
      connection_id: null,
      provider: null,
      kind: "schedule",
      allowed_actions: ["pause", "test", "delete"],
    });
    render(<TriggerNodeControls nodeId="n1" />);

    expect(screen.queryByTestId("trigger-listen")).toBeNull();
    expect(
      screen.getByRole("button", { name: "View Events" }),
    ).toBeInTheDocument();
  });

  it("has no consent row for a trigger without a connection", () => {
    mockTrigger = makeTrigger({
      connection_id: null,
      provider: null,
      kind: "schedule",
    });
    render(<TriggerNodeControls nodeId="n1" />);

    expect(screen.queryByText("Allow background runs")).toBeNull();
  });
});
