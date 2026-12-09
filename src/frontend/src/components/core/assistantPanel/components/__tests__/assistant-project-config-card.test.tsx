import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { AxiosError, type AxiosResponse } from "axios";
import { useState } from "react";
import { api } from "@/controllers/API/api";
import type {
  ProjectConfigAction,
  ProjectConfigChange,
} from "@/controllers/API/queries/agentic";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";
import type { AssistantMessage } from "../../assistant-panel.types";
import { AssistantMessageBody } from "../assistant-message-body";
import {
  PROJECT_CHANGED,
  ProjectConfigCard,
} from "../assistant-project-config-card";

// The HTTP boundary is the only stand-in: the project save hook, the version check and the stores are real.
jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn() },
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

/** The server: the project as saved, which a PATCH replaces, and the open flow's version. */
let saved: Record<string, unknown>;
function serve({
  flowToken = "token-before",
  saveResult = {},
}: {
  flowToken?: string;
  saveResult?: Record<string, unknown>;
} = {}) {
  mockGet.mockImplementation(async (url: string) => {
    if (url.endsWith("/projects/project-1")) {
      return { data: { folder: { project_config: saved } } };
    }
    if (url.endsWith("/flows/agent/version-state")) {
      return { data: { version_token: flowToken } };
    }
    if (url.endsWith("/flows/agent")) {
      return {
        data: {
          id: "agent",
          name: "Agent",
          version_token: flowToken,
          data: { nodes: [], edges: [] },
        },
      };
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

/** A card with its status kept the way the chat hook keeps it. */
function Card({ action }: { action: ProjectConfigAction }) {
  const [status, setStatus] = useState(action.status);
  return (
    <ProjectConfigCard action={{ ...action, status }} onResolve={setStatus} />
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

function refusal(detail: unknown) {
  return new AxiosError("Request failed", "ERR_BAD_REQUEST", undefined, null, {
    status: 422,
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

  it("says what the save kept and skipped", async () => {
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

  it("adopts the open flow a save rewrote instead of raising a conflict", async () => {
    serve({ flowToken: "token-after" });
    useFlowsManagerStore.setState({
      currentFlowId: "agent",
      currentFlow: {
        id: "agent",
        name: "Agent",
        version_token: "token-before",
        data: { nodes: [], edges: [] },
      } as unknown as FlowType,
    });
    renderCards(MESSAGES);

    fireEvent.click(screen.getByRole("button", { name: /Apply/ }));

    expect(await screen.findByText("Applied")).toBeInTheDocument();
    expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
      "token-after",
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

  function renderMessage(message: Partial<AssistantMessage>) {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AssistantMessageBody
          message={{ ...base, ...message }}
          isGeneratingCode={false}
        />
      </QueryClientProvider>,
    );
  }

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
