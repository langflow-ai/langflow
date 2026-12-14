import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import axios, { AxiosError, type AxiosResponse } from "axios";
import { useState } from "react";
import { api } from "@/controllers/API/api";
import type {
  ProjectConfigAction,
  ProjectConfigChange,
} from "@/controllers/API/queries/agentic";
import {
  noConflict,
  onServer,
  openFlow,
  projectSave,
  setOnCanvas,
  startOpenFlowServer,
  stopAutosave,
} from "@/hooks/flows/__tests__/open-flow-server";
import { projectSaveReply } from "@/hooks/flows/__tests__/project-save-reply";
import useAuthStore from "@/stores/authStore";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowType } from "@/types/flow";
import type { AssistantMessage } from "../../assistant-panel.types";
import { AssistantMessageBody } from "../assistant-message-body";
import {
  PROJECT_CHANGED,
  ProjectConfigCard,
} from "../assistant-project-config-card";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn(), post: jest.fn() },
}));
// Jest cannot load these ESM packages; none is under test.
jest.mock("remark-gfm", () => () => {});
jest.mock("@/components/core/codeTabsComponent", () => () => null);
jest.mock("@xyflow/react", () => ({
  ReactFlow: () => null,
  ReactFlowProvider: ({ children }: { children?: React.ReactNode }) => (
    <>{children}</>
  ),
  Background: () => null,
}));
const mockGet = api.get as jest.Mock;
const mockPatch = api.patch as jest.Mock;

const SAVED = {
  agent_flow_id: "agent",
  n_messages: 20,
  system_prompt: "Answer.",
};
const INSTRUCTIONS =
  "You are a support agent.\nCite a source for every claim.\nEND_OF_INSTRUCTIONS";

function change(
  key: string,
  before: unknown,
  after: unknown,
): ProjectConfigChange {
  return {
    key,
    label: { n_messages: "History messages" }[key] ?? "Instructions",
    before,
    after,
    removed: false,
    before_text: before == null ? null : String(before),
    after_text: String(after),
  };
}

function proposal(
  id: string,
  ...changes: ProjectConfigChange[]
): ProjectConfigAction {
  return {
    id,
    type: "edit_project_config",
    project_id: "project-1",
    project_name: "Support harness",
    changes,
    status: "pending",
  };
}

const MESSAGES = proposal("p1", change("n_messages", 20, 7));
const PROMPT = proposal("p2", change("system_prompt", "Answer.", INSTRUCTIONS));

/** The server: the project as saved, which a PATCH replaces. */
let saved: Record<string, unknown>;
function serve({
  saveResult = {},
}: {
  saveResult?: Record<string, unknown>;
} = {}) {
  mockGet.mockImplementation(async (url: string) => {
    if (url.endsWith("/projects/project-1")) {
      return { data: { folder: { project_config: saved } } };
    }
    throw new Error(`unexpected GET ${url}`);
  });
  mockPatch.mockImplementation(
    async (_url: string, body: { project_config: Record<string, unknown> }) => {
      saved = body.project_config;
      return { data: { flows_updated: 1, ...saveResult } };
    },
  );
}

function Card({ action }: { action: ProjectConfigAction }) {
  const [current, setCurrent] = useState(action);
  return (
    <ProjectConfigCard
      key={current.status}
      action={current}
      onResolve={(status, summary) =>
        setCurrent({ ...action, status, summary })
      }
    />
  );
}

function renderCards(...actions: ProjectConfigAction[]) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      {actions.map((action) => (
        <Card key={action.id} action={action} />
      ))}
    </QueryClientProvider>,
  );
}

function refusal(detail: unknown, status = 422) {
  return new AxiosError("Request failed", "ERR_BAD_REQUEST", undefined, null, {
    status,
    data: { detail },
  } as AxiosResponse);
}

beforeEach(() => {
  jest.clearAllMocks();
  saved = { ...SAVED };
  useFlowConflictStore.setState({ conflict: null });
  useFlowsManagerStore.setState({ currentFlow: undefined, currentFlowId: "" });
  useFlowStore.setState({ userEditedSinceLoad: false });
});

describe("ProjectConfigCard", () => {
  it("shows each change by label, and its whole value after Show more", () => {
    serve();
    renderCards(proposal("p1", change("n_messages", 20, 7), PROMPT.changes[0]));

    expect(screen.getByText(/Support harness/)).toBeInTheDocument();
    expect(screen.getByText("History messages")).toBeInTheDocument();
    expect(screen.getByText("Instructions")).toBeInTheDocument();
    expect(screen.queryByText(/END_OF_INSTRUCTIONS/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Show more/ }));

    expect(
      screen.getByText(
        (_, node) =>
          node?.tagName === "SPAN" && node.textContent === INSTRUCTIONS,
      ),
    ).toBeInTheDocument();
  });

  it("applies two cards from one turn, and the second keeps the first's change", async () => {
    serve();
    renderCards(MESSAGES, PROMPT);
    const [applyMessages, applyPrompt] = screen.getAllByRole("button", {
      name: /Apply/,
    });

    fireEvent.click(applyMessages);
    expect(await screen.findByText("Applied")).toBeInTheDocument();
    fireEvent.click(applyPrompt);

    await waitFor(() => expect(screen.getAllByText("Applied")).toHaveLength(2));
    expect(saved).toEqual({
      ...SAVED,
      n_messages: 7,
      system_prompt: INSTRUCTIONS,
    });
    expect(screen.queryByText(PROJECT_CHANGED)).toBeNull();
  });

  it("keeps both changes when the second card is applied while the first one saves", async () => {
    serve();
    let releaseFirstSave = () => {};
    mockPatch.mockImplementationOnce(
      async (
        _url: string,
        body: { project_config: Record<string, unknown> },
      ) => {
        await new Promise<void>((resolve) => {
          releaseFirstSave = resolve;
        });
        saved = body.project_config;
        return { data: { flows_updated: 1 } };
      },
    );
    renderCards(MESSAGES, PROMPT);
    const [applyMessages, applyPrompt] = screen.getAllByRole("button", {
      name: /Apply/,
    });

    fireEvent.click(applyMessages);
    await waitFor(() => expect(mockPatch).toHaveBeenCalledTimes(1));
    fireEvent.click(applyPrompt);
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    releaseFirstSave();

    await waitFor(() => expect(screen.getAllByText("Applied")).toHaveLength(2));
    expect(saved).toEqual({
      ...SAVED,
      n_messages: 7,
      system_prompt: INSTRUCTIONS,
    });
  });

  it("saves nothing when a changed key's saved value moved since the proposal", async () => {
    serve();
    saved = { ...SAVED, n_messages: 30 };
    renderCards(MESSAGES);

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(await screen.findByText(PROJECT_CHANGED)).toBeInTheDocument();
    expect(mockPatch).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /Apply/ })).toBeInTheDocument();
  });

  it("sends the original config separately and stays pending if the project changed while saving", async () => {
    serve();
    const conflict = "The project changed during save. Reload and try again.";
    mockPatch.mockRejectedValueOnce(refusal(conflict, 409));
    renderCards(MESSAGES);

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(await screen.findByText(conflict)).toBeInTheDocument();
    expect(mockPatch.mock.calls[0][1]).toEqual({
      expected_project_config: SAVED,
      project_config: { ...SAVED, n_messages: 7 },
    });
    expect(screen.getByRole("button", { name: /Apply/ })).toBeEnabled();
  });

  it("removes a key the change removes and keeps the rest", async () => {
    serve();
    renderCards(
      proposal("p3", {
        ...change("system_prompt", "Answer.", undefined),
        removed: true,
        after_text: null,
      }),
    );

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(await screen.findByText("Applied")).toBeInTheDocument();
    expect(saved).toEqual({ agent_flow_id: "agent", n_messages: 20 });
  });

  it("says what the save kept and skipped after the card remounts", async () => {
    serve({ saveResult: { fields_skipped: 2, flows_locked: 1 } });
    renderCards(MESSAGES);

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(
      await screen.findByText("Kept 2 fields you edited on the canvas."),
    ).toBeInTheDocument();
    expect(screen.getByText("Skipped 1 locked flow.")).toBeInTheDocument();
  });

  it("shows the route's refusal and keeps the change pending", async () => {
    serve();
    mockPatch.mockRejectedValue(
      refusal({ code: "project_locked", message: "Unlock the project first." }),
    );
    renderCards(MESSAGES);

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(
      await screen.findByText("Unlock the project first."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Applied")).toBeNull();
  });

  it("removes the card on Dismiss without saving", () => {
    serve();
    renderCards(MESSAGES);

    fireEvent.click(screen.getByRole("button", { name: /Dismiss/ }));

    expect(screen.queryByText("History messages")).toBeNull();
    expect(mockGet).not.toHaveBeenCalled();
    expect(mockPatch).not.toHaveBeenCalled();
  });
});

describe("Applying while the flow is open on the canvas", () => {
  const ME = { id: "user-1", username: "me" };

  const flowAt = (version: number, nMessages: number) =>
    ({
      id: "agent",
      name: "Agent",
      folder_id: "project-1",
      version_token: `token-${version}`,
      updated_at: `2026-12-10T00:00:0${version}Z`,
      data: {
        nodes: [
          {
            id: "Agent-1",
            type: "genericNode",
            position: { x: 0, y: 0 },
            data: {
              id: "Agent-1",
              type: "Agent",
              node: {
                display_name: "Agent",
                template: {
                  n_messages: {
                    name: "n_messages",
                    type: "int",
                    show: true,
                    value: nMessages,
                  },
                },
              },
            },
          },
        ],
        edges: [],
        viewport: { x: 0, y: 0, zoom: 1 },
      },
    }) as unknown as FlowType;
  const onCanvas = () =>
    useFlowStore.getState().nodes[0].data.node.template.n_messages.value;

  function serveOpenFlow() {
    mockGet.mockImplementation(async (url: string) => {
      if (/\/projects\/project-\d$/.test(url)) {
        return { data: { folder: { project_config: saved } } };
      }
      throw new Error(`unexpected GET ${url}`);
    });
    mockPatch.mockImplementation(
      async (
        url: string,
        body: { project_config: Record<string, unknown> },
      ) => {
        saved = body.project_config;
        if (!url.endsWith("/projects/project-1")) {
          return { data: { id: "project-2", flows_updated: 1 } };
        }
        return {
          data: {
            id: "project-1",
            ...projectSaveReply("agent", flowAt(1, 20), flowAt(2, 7), {
              version_token: "token-1",
              last_modified_by: ME.id,
              last_modified_by_username: ME.username,
              updated_at: "2026-12-10T00:00:01Z",
            }),
          },
        };
      },
    );
  }

  beforeEach(() => {
    serveOpenFlow();
    useAuthStore.setState({ userData: ME } as never);
    useFlowsManagerStore.getState().setCurrentFlow(flowAt(1, 20));
    useFlowStore.setState({ onFlowPage: true, flowPool: {} });
    useVersionPreviewStore.getState().clearPreview();
  });

  const openVersionHistory = () =>
    useVersionPreviewStore.getState().setPreview([], [], "Current Draft");

  it("keeps the pending edit when autosave fires during the project read", async () => {
    jest.useFakeTimers();
    try {
      startOpenFlowServer();
      openFlow({ autosaveAfterMs: 100 });
      const patchFlow = mockPatch.getMockImplementation()!;
      mockPatch.mockImplementation(async (url: string, ...args: unknown[]) =>
        url.endsWith("/projects/project-1")
          ? { data: await projectSave()() }
          : patchFlow(url, ...args),
      );
      let release = () => {};
      const held = new Promise<void>((resolve) => {
        release = resolve;
      });
      mockGet.mockImplementationOnce(async () => {
        await held;
        return { data: { folder: { project_config: null } } };
      });
      renderCards(proposal("first", change("n_messages", null, 7)));
      setOnCanvas("Agent-1", "n_messages", 12);
      fireEvent.click(screen.getByRole("button", { name: /Apply/ }));
      await act(() => jest.advanceTimersByTimeAsync(500));
      expect(mockGet).toHaveBeenCalledTimes(1);
      release();
      await act(() => jest.advanceTimersByTimeAsync(500));

      expect(onCanvas()).toBe(12);
      expect(onServer("Agent-1", "n_messages")).toBe(12);
      expect(screen.getByText(/Kept 1 field/)).toBeInTheDocument();
      noConflict();
    } finally {
      stopAutosave();
      useFlowStore.setState({ autoSaveFlow: undefined });
      jest.useRealTimers();
    }
  });

  it("never patches after the project read outlives the save deadline", async () => {
    const timeout = axios.defaults.timeout;
    jest.useFakeTimers();
    axios.defaults.timeout = 750;
    try {
      mockGet.mockImplementationOnce(async () => {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        return { data: { folder: { project_config: saved } } };
      });
      renderCards(MESSAGES);
      fireEvent.click(screen.getByRole("button", { name: /Apply/ }));
      await act(() => jest.advanceTimersByTimeAsync(1500));
      expect(screen.getByText(/taking too long to respond/)).toBeVisible();
      expect(mockPatch).not.toHaveBeenCalled();
      expect(onCanvas()).toBe(20);
    } finally {
      axios.defaults.timeout = timeout;
      jest.useRealTimers();
    }
  });

  it("keeps the card pending and stops retries once the save times out", async () => {
    const timeout = axios.defaults.timeout;
    jest.useFakeTimers();
    axios.defaults.timeout = 750;
    try {
      mockPatch.mockRejectedValueOnce(
        new AxiosError("offline", "ERR_NETWORK", undefined, {}),
      );
      renderCards(MESSAGES);
      fireEvent.click(screen.getByRole("button", { name: /Apply/ }));
      await act(async () => {
        await jest.advanceTimersByTimeAsync(1500);
      });
      expect(mockPatch).toHaveBeenCalledTimes(1);
      expect(
        screen.getByText(/taking too long to respond/),
      ).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Apply/ })).toBeEnabled();
      expect(onCanvas()).toBe(20);
      expect(saved).toEqual(SAVED);
    } finally {
      axios.defaults.timeout = timeout;
      jest.useRealTimers();
    }
  });

  it("says Applied only once the canvas holds the new setting", async () => {
    let onCanvasWhenApplied: unknown;
    function Card() {
      const [status, setStatus] = useState(MESSAGES.status);
      return (
        <ProjectConfigCard
          action={{ ...MESSAGES, status }}
          onResolve={(next) => {
            onCanvasWhenApplied = onCanvas();
            setStatus(next);
          }}
        />
      );
    }
    render(
      <QueryClientProvider client={new QueryClient()}>
        <Card />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(await screen.findByText("Applied")).toBeInTheDocument();
    expect(onCanvasWhenApplied).toBe(7);
    expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
      "token-2",
    );
  });

  it("saves nothing while version history is open on the flow, and applies once it is closed", async () => {
    openVersionHistory();
    renderCards(MESSAGES);

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(
      await screen.findByText(/Close version history to apply/),
    ).toBeInTheDocument();
    expect(mockPatch).not.toHaveBeenCalled();
    expect(onCanvas()).toBe(20);

    act(() => useVersionPreviewStore.getState().clearPreview());
    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(await screen.findByText("Applied")).toBeInTheDocument();
    expect(onCanvas()).toBe(7);
  });

  it("applies another project's settings while version history is open on the flow", async () => {
    openVersionHistory();
    renderCards({ ...MESSAGES, project_id: "project-2" });

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(await screen.findByText("Applied")).toBeInTheDocument();
  });

  it("takes a colleague's save of the open flow when the card saves another project", async () => {
    const projects = mockGet.getMockImplementation()!;
    mockGet.mockImplementation(async (url: string) => {
      if (url.endsWith("/flows/agent/version-state")) {
        return {
          data: {
            version_token: "token-2",
            last_modified_by: "user-2",
            last_modified_by_username: "carlos",
            updated_at: "2026-12-10T00:00:02Z",
          },
        };
      }
      if (url.endsWith("/flows/agent")) return { data: flowAt(2, 7) };
      return projects(url);
    });
    renderCards({ ...MESSAGES, project_id: "project-2" });

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(await screen.findByText("Applied")).toBeInTheDocument();
    expect(onCanvas()).toBe(7);
    expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
      "token-2",
    );
    expect(useFlowConflictStore.getState().conflict).toBeNull();
  });
});

describe("A message with a harness config card", () => {
  const base: AssistantMessage = {
    id: "m1",
    role: "assistant",
    content: "",
    timestamp: new Date(),
    status: "complete",
    flowActions: [MESSAGES],
  };

  function renderMessage(
    message: Partial<AssistantMessage>,
    onUpdateFlowAction = jest.fn(),
  ) {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AssistantMessageBody
          message={{ ...base, ...message }}
          isGeneratingCode={false}
          onUpdateFlowAction={onUpdateFlowAction}
        />
      </QueryClientProvider>,
    );
  }

  it("passes only counts and rewritten flow IDs back to the conversation", async () => {
    const summary = { fields_skipped: 1, flows_locked: 2 };
    serve({
      saveResult: {
        ...summary,
        project_config: SAVED,
        flow_rewrites: { "other-flow": { version_token: "new" } },
      },
    });
    const update = jest.fn();
    renderMessage({}, update);

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    await waitFor(() =>
      expect(update).toHaveBeenCalledWith(
        base.id,
        MESSAGES.id,
        "applied",
        summary,
        ["other-flow"],
      ),
    );
  });

  it("shows a flow proposal next to the card", () => {
    renderMessage({
      flowProposalStatus: "pending",
      pendingFlowProposal: {
        flow: { data: { nodes: [], edges: [] } },
        name: "Support flow",
        nodeCount: 2,
        edgeCount: 1,
      },
    });

    expect(screen.getByText("History messages")).toBeInTheDocument();
    expect(screen.getByText("Support flow")).toBeInTheDocument();
  });

  it.each([
    ["errored", { status: "error", error: "The model failed." }],
    ["cancelled", { status: "cancelled" }],
  ] as const)("keeps the card in a %s message", (_, ending) => {
    renderMessage(ending);

    expect(screen.getByText("History messages")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Apply/ })).toBeInTheDocument();
  });
});
