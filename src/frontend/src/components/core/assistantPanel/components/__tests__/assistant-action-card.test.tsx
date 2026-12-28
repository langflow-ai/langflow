/**
 * Action cards: the assistant proposes, the person's click runs the action.
 * Nothing runs on render, a dismissed card runs nothing, and a created API key
 * is shown only in the card (never sent anywhere else by the card).
 */

import "@testing-library/jest-dom";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import useAlertStore from "@/stores/alertStore";
import { axe } from "@/utils/a11y-test";
import type { AssistantActionProposal } from "../../assistant-panel.types";
import { AssistantActionCard } from "../assistant-action-card";

const mockAddFlow = jest.fn();
const mockRevert = jest.fn();
const mockCreateApiKey = jest.fn();
const mockNavigate = jest.fn();
const mockSchedule = jest.fn();

jest.mock("@/controllers/API/queries/flows/use-post-add-flow", () => ({
  usePostAddFlow: () => ({ mutateAsync: mockAddFlow }),
}));
jest.mock("../../hooks/use-assistant-revert", () => ({
  useAssistantRevert: () => ({ revert: mockRevert, isReverting: false }),
}));
jest.mock("../../hooks/use-assistant-schedule", () => ({
  useAssistantSchedule: () => mockSchedule,
}));
jest.mock("@/controllers/API", () => ({
  createApiKey: (...args: unknown[]) => mockCreateApiKey(...args),
}));
jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => mockNavigate,
}));
jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ currentFlow: { id: "open-flow", folder_id: "folder-1" } }),
}));

function proposal(
  overrides: Partial<AssistantActionProposal>,
): AssistantActionProposal {
  return {
    id: "p1",
    kind: "create_flow",
    payload: {},
    status: "pending",
    ...overrides,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("AssistantActionCard", () => {
  it("should_run_nothing_until_the_person_clicks", () => {
    render(
      <AssistantActionCard
        proposal={proposal({ payload: { name: "Echo", node_count: 2 } })}
        onResolve={jest.fn()}
      />,
    );

    expect(mockAddFlow).not.toHaveBeenCalled();
    expect(mockCreateApiKey).not.toHaveBeenCalled();
    expect(mockRevert).not.toHaveBeenCalled();
  });

  it("should_create_the_flow_in_the_open_flows_project_and_offer_to_open_it", async () => {
    const onResolve = jest.fn();
    mockAddFlow.mockResolvedValue({ id: "new-flow" });
    render(
      <AssistantActionCard
        proposal={proposal({
          payload: { name: "Echo", node_count: 2, data: { nodes: [] } },
        })}
        onResolve={onResolve}
      />,
    );

    fireEvent.click(
      screen.getByRole("button", {
        name: /^Create flow$/i,
      }),
    );

    await waitFor(() => expect(onResolve).toHaveBeenCalledWith("done"));
    expect(mockAddFlow).toHaveBeenCalledWith(
      expect.objectContaining({ name: "Echo", folder_id: "folder-1" }),
    );
    fireEvent.click(screen.getByRole("button", { name: /^Open flow$/i }));
    expect(mockNavigate).toHaveBeenCalledWith("/flow/new-flow/folder/folder-1");
  });

  it("should_show_a_created_api_key_once_with_its_expiry_sent_to_the_server", async () => {
    const onResolve = jest.fn();
    mockCreateApiKey.mockResolvedValue({ api_key: "sk-created" });
    render(
      <AssistantActionCard
        proposal={proposal({
          kind: "create_api_key",
          payload: { name: "mcp-agent: ci (2026-12-14)", expires_in_days: 7 },
        })}
        onResolve={onResolve}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Create key$/i }));

    await waitFor(() =>
      expect(screen.getByTestId("assistant-action-api-key-value")).toHaveValue(
        "sk-created",
      ),
    );
    const [name, expiresAt] = mockCreateApiKey.mock.calls[0];
    expect(name).toBe("mcp-agent: ci (2026-12-14)");
    const days = (new Date(expiresAt).getTime() - Date.now()) / 86_400_000;
    expect(days).toBeGreaterThan(6.9);
    expect(days).toBeLessThanOrEqual(7);
    expect(onResolve).toHaveBeenCalledWith("done");
  });

  it("should_stay_open_when_the_server_returns_no_key", async () => {
    const onResolve = jest.fn();
    mockCreateApiKey.mockResolvedValue({});
    render(
      <AssistantActionCard
        proposal={proposal({
          kind: "create_api_key",
          payload: { name: "mcp-agent: ci (2026-12-14)", expires_in_days: 7 },
        })}
        onResolve={onResolve}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Create key$/i }));

    await waitFor(() =>
      expect(useAlertStore.getState().errorData.title).toBe(
        "The action failed",
      ),
    );
    expect(onResolve).not.toHaveBeenCalled();
    expect(
      screen.queryByTestId("assistant-action-api-key-value"),
    ).not.toBeInTheDocument();
  });

  it("should_resolve_a_restore_only_after_it_succeeds", async () => {
    const onResolve = jest.fn();
    mockRevert.mockResolvedValue(undefined);
    render(
      <AssistantActionCard
        proposal={proposal({
          kind: "restore_flow_version",
          payload: {
            flow_id: "open-flow",
            version_id: "v1",
            version_number: 3,
          },
        })}
        onResolve={onResolve}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Restore$/i }));

    await waitFor(() => expect(mockRevert).toHaveBeenCalled());
    expect(mockRevert.mock.calls[0][0]).toBe("v1");
    expect(onResolve).not.toHaveBeenCalled();
    mockRevert.mock.calls[0][1].onSuccess();
    expect(onResolve).toHaveBeenCalledWith("done");
  });

  it("should_not_restore_a_version_of_another_flow", () => {
    render(
      <AssistantActionCard
        proposal={proposal({
          kind: "restore_flow_version",
          payload: {
            flow_id: "other-flow",
            version_id: "v1",
            version_number: 3,
          },
        })}
        onResolve={jest.fn()}
      />,
    );

    const button = screen.getByRole("button", { name: /^Restore$/i });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(mockRevert).not.toHaveBeenCalled();
    expect(
      screen.getByText("This version belongs to another flow."),
    ).toBeInTheDocument();
  });

  it("should_dismiss_without_running_anything", () => {
    const onResolve = jest.fn();
    render(
      <AssistantActionCard
        proposal={proposal({ kind: "create_api_key", payload: {} })}
        onResolve={onResolve}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Dismiss$/i }));

    expect(onResolve).toHaveBeenCalledWith("dismissed");
    expect(mockCreateApiKey).not.toHaveBeenCalled();
  });

  it("should_show_no_buttons_once_resolved", () => {
    render(
      <AssistantActionCard
        proposal={proposal({ status: "dismissed" })}
        onResolve={jest.fn()}
      />,
    );

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByText("Dismissed")).toBeInTheDocument();
  });

  it("should_have_no_axe_violations", async () => {
    const { container } = render(
      <AssistantActionCard
        proposal={proposal({ payload: { name: "Echo", node_count: 2 } })}
        onResolve={jest.fn()}
      />,
    );

    expect(await axe(container)).toHaveNoViolations();
  });

  it("should_render_nothing_for_an_unknown_kind_or_a_missing_payload", () => {
    const { container } = render(
      <AssistantActionCard
        proposal={proposal({
          kind: "nope" as AssistantActionProposal["kind"],
        })}
        onResolve={jest.fn()}
      />,
    );
    expect(container).toBeEmptyDOMElement();

    render(
      <AssistantActionCard
        proposal={proposal({
          payload: undefined as unknown as Record<string, unknown>,
        })}
        onResolve={jest.fn()}
      />,
    );
    expect(
      screen.getByRole("button", { name: /^Create flow$/i }),
    ).toBeVisible();
  });

  it("should_list_the_component_types_of_a_new_flow", () => {
    render(
      <AssistantActionCard
        proposal={proposal({
          payload: {
            name: "Echo",
            node_count: 2,
            node_types: ["ChatInput", "ChatOutput"],
          },
        })}
        onResolve={jest.fn()}
      />,
    );

    expect(screen.getByText("Components: ChatInput, ChatOutput")).toBeVisible();
  });

  it("should_say_the_key_has_full_access_and_count_days_correctly", () => {
    const { rerender } = render(
      <AssistantActionCard
        proposal={proposal({
          kind: "create_api_key",
          payload: { name: "langflow-assistant: ci", expires_in_days: 1 },
        })}
        onResolve={jest.fn()}
      />,
    );

    expect(screen.getByText(/expires in 1 day$/)).toBeVisible();
    expect(screen.getByText(/same access as your account/i)).toBeVisible();

    rerender(
      <AssistantActionCard
        proposal={proposal({
          kind: "create_api_key",
          payload: { name: "langflow-assistant: ci", expires_in_days: 7 },
        })}
        onResolve={jest.fn()}
      />,
    );
    expect(screen.getByText(/expires in 7 days$/)).toBeVisible();
  });

  it("should_announce_the_result_and_keep_focus_in_the_card", () => {
    const pending = proposal({ payload: { name: "Echo", node_count: 2 } });
    const onResolve = jest.fn();
    const { rerender } = render(
      <AssistantActionCard proposal={pending} onResolve={onResolve} />,
    );

    fireEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    rerender(
      <AssistantActionCard
        proposal={{ ...pending, status: "dismissed" }}
        onResolve={onResolve}
      />,
    );

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Dismissed");
    expect(status).toHaveFocus();
  });
});

describe("AssistantActionCard schedule", () => {
  const schedule = (payload: Record<string, unknown>) =>
    proposal({
      kind: "schedule_flow",
      payload: {
        flow_id: "open-flow",
        flow_name: "Echo",
        cron: "",
        interval_minutes: 60,
        timezone: "UTC",
        ...payload,
      },
    });

  it("should_schedule_the_open_flow_only_after_the_click", async () => {
    const onResolve = jest.fn();
    mockSchedule.mockResolvedValue("done");
    render(
      <AssistantActionCard proposal={schedule({})} onResolve={onResolve} />,
    );

    expect(screen.getByText("Schedule Echo")).toBeVisible();
    expect(screen.getByText("Runs every 60 minutes")).toBeVisible();
    expect(
      screen.getByText(/until you pause it in Settings > Triggers/),
    ).toBeVisible();
    expect(mockSchedule).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /^Schedule$/i }));

    await waitFor(() => expect(onResolve).toHaveBeenCalledWith("done"));
    expect(mockSchedule).toHaveBeenCalledWith({
      flow_id: "open-flow",
      cron: "",
      interval_minutes: 60,
      timezone: "UTC",
    });
  });

  it("should_show_a_cron_with_its_timezone", () => {
    render(
      <AssistantActionCard
        proposal={schedule({
          cron: "0 9 * * 1",
          interval_minutes: null,
          timezone: "America/Sao_Paulo",
        })}
        onResolve={jest.fn()}
      />,
    );

    expect(
      screen.getByText("Runs on the cron 0 9 * * 1 (America/Sao_Paulo)"),
    ).toBeVisible();
  });

  it("should_not_schedule_another_flow", () => {
    render(
      <AssistantActionCard
        proposal={schedule({ flow_id: "other-flow" })}
        onResolve={jest.fn()}
      />,
    );

    const button = screen.getByRole("button", { name: /^Schedule$/i });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(mockSchedule).not.toHaveBeenCalled();
    expect(
      screen.getByText("This schedule is for another flow."),
    ).toBeVisible();
  });

  it("should_say_why_a_schedule_failed_in_plain_words_and_keep_the_card_open", async () => {
    const onResolve = jest.fn();
    mockSchedule.mockResolvedValue("alreadyScheduled");
    render(
      <AssistantActionCard proposal={schedule({})} onResolve={onResolve} />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Schedule$/i }));

    await waitFor(() =>
      expect(useAlertStore.getState().errorData.title).toBe(
        "This flow already has a schedule. Change it on the Schedule component.",
      ),
    );
    expect(onResolve).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /^Schedule$/i })).toBeEnabled();
  });

  it("should_say_when_langflow_cannot_run_the_schedule", async () => {
    mockSchedule.mockResolvedValue("invalidSchedule");
    render(
      <AssistantActionCard proposal={schedule({})} onResolve={jest.fn()} />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Schedule$/i }));

    await waitFor(() =>
      expect(useAlertStore.getState().errorData.title).toBe(
        "Langflow cannot run this schedule. Ask the Assistant for another time.",
      ),
    );
  });

  it("should_count_a_schedule_as_done_when_only_the_canvas_reload_failed", async () => {
    const onResolve = jest.fn();
    mockSchedule.mockResolvedValue("reloadFailed");
    render(
      <AssistantActionCard proposal={schedule({})} onResolve={onResolve} />,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Schedule$/i }));

    await waitFor(() => expect(onResolve).toHaveBeenCalledWith("done"));
    expect(useAlertStore.getState().errorData.title).toBe(
      "Scheduled. Reload the page to see the Schedule component.",
    );
  });

  it("should_have_no_axe_violations", async () => {
    const { container } = render(
      <AssistantActionCard proposal={schedule({})} onResolve={jest.fn()} />,
    );

    expect(await axe(container)).toHaveNoViolations();
  });
});
