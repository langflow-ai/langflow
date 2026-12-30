import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ReactFlowProvider } from "@xyflow/react";
import { FlowEditCarousel } from "@/components/core/assistantPanel/components/assistant-flow-edit-card";
import { AssistantFlowPreview } from "@/components/core/assistantPanel/components/assistant-flow-preview";
import { applyFlowUpdate } from "@/components/core/assistantPanel/helpers/apply-flow-update";
import { useAssistantChat } from "@/components/core/assistantPanel/hooks/use-assistant-chat";
import { SidebarProvider } from "@/components/ui/sidebar";
import { api } from "@/controllers/API/api";
import { postAssistStream } from "@/controllers/API/queries/agentic";
import useAutoSaveFlow from "@/hooks/flows/use-autosave-flow";
import { checkFlowVersion } from "@/hooks/flows/use-check-flow-version";
import useRestoreVersion from "@/hooks/flows/use-restore-version";
import useSaveFlow from "@/hooks/flows/use-save-flow";
import useAuthStore from "@/stores/authStore";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowType } from "@/types/flow";
import FlowVersionSidebarContent from "../FlowVersionSidebarContent";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn(), post: jest.fn() },
}));
jest.mock("@/controllers/API/queries/agentic", () => ({
  postAssistStream: jest.fn(),
}));

const agent = (id: string, prompt: string) => ({
  id,
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: {
    id,
    type: "Agent",
    node: {
      display_name: "Agent",
      template: { system_prompt: { value: prompt } },
      outputs: [],
    },
  },
});

const flowOf = (...nodes: ReturnType<typeof agent>[]) =>
  ({
    id: "flow",
    name: "Greeter",
    description: "",
    data: { nodes, edges: [], viewport: { x: 0, y: 0, zoom: 1 } },
  }) as unknown as FlowType;

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>
    <ReactFlowProvider>
      <SidebarProvider>{children}</SidebarProvider>
    </ReactFlowProvider>
  </QueryClientProvider>
);

const prompts = (nodes: unknown[] = useFlowStore.getState().nodes) =>
  (nodes as ReturnType<typeof agent>[]).map(
    ({ data }) => data.node.template.system_prompt.value,
  );
const savedPrompts = () =>
  (api.patch as jest.Mock).mock.calls.map(([, { data }]) =>
    prompts(data.nodes),
  );

const type = (prompt: string) =>
  act(() =>
    useFlowStore
      .getState()
      .setNode("Agent-1", agent("Agent-1", prompt) as never),
  );
const rename = (name: string) =>
  act(() =>
    useFlowStore.getState().setNode("Agent-1", (node) => {
      const component = { ...node.data.node, display_name: name };
      return { ...node, data: { ...node.data, node: component } } as never;
    }),
  );
const save = async (flow?: FlowType) => {
  const { result } = renderHook(() => useSaveFlow(), { wrapper });
  await act(() => result.current(flow));
};
const startAutosave = () => {
  const { result } = renderHook(() => useAutoSaveFlow(), { wrapper });
  useFlowStore.setState({ autoSaveFlow: result.current });
  return result.current;
};
const openHistory = () =>
  render(<FlowVersionSidebarContent flowId="flow" />, { wrapper });
const openOldVersion = async (tag = "v1") => {
  await userEvent.click(await screen.findByText(tag));
  await waitFor(() => expect(prompts()).toEqual([`old ${tag}`]));
};

beforeEach(() => {
  localStorage.clear();
  useFlowConflictStore.getState().clearConflict();
  const flow = {
    ...flowOf(agent("Agent-1", "today"), agent("Agent-2", "new")),
    version_token: "mine",
  };
  const versions = ["v1", "v2"].map((tag) => ({
    id: tag,
    version_tag: tag,
    data: flowOf(agent("Agent-1", `old ${tag}`)).data,
  }));
  versions.push({ id: "last", version_tag: "last", data: flow.data });
  (api.get as jest.Mock).mockImplementation(async (url: string) => ({
    data: versions.find(({ id }) => url.endsWith(`/${id}`)) ?? {
      ...flow,
      version_token: "newer",
      entries: versions.map(({ data, ...entry }) => entry),
      max_entries: 50,
    },
  }));
  (api.patch as jest.Mock)
    .mockReset()
    .mockImplementation(async (_url, body) => ({ data: { ...flow, ...body } }));
  useFlowsManagerStore.setState({ flows: [flow] });
  useFlowsManagerStore.getState().setCurrentFlow(flow);
  useFlowStore.setState({
    onFlowPage: true,
    userEditedSinceLoad: true,
    autoSaveFlow: undefined,
    reactFlowInstance: {
      fitView: () => {},
      getViewport: () => ({ x: 5, y: 5, zoom: 2 }),
      screenToFlowPosition: (position: unknown) => position,
    } as never,
  });
});

it("saves no old version when a run ends while that version is open", async () => {
  const history = openHistory();
  await openOldVersion();
  act(() =>
    useFlowStore
      .getState()
      .setNode("Agent-1", (node) => ({ ...node }), false, undefined, {
        autoSave: false,
      }),
  );
  history.unmount();
  expect(prompts()).toEqual(["today", "new"]);
  await save(useFlowStore.getState().currentFlow);
  expect(api.patch).not.toHaveBeenCalled();
});

it("saves the flow when the page is left while an old version is open", async () => {
  type("tomorrow");
  openHistory();
  await openOldVersion();
  await save();
  expect(savedPrompts()).toEqual([["tomorrow", "new"]]);
  expect(useFlowStore.getState().currentFlow).toEqual(
    useFlowsManagerStore.getState().currentFlow,
  );
});

it("saves pending changes when the history opens", async () => {
  startAutosave();
  type("tomorrow");
  openHistory();
  await waitFor(() => expect(savedPrompts()).toEqual([["tomorrow", "new"]]));
});

it("doesn't take a change of the old version for an edit of the flow", async () => {
  useFlowStore.setState({ userEditedSinceLoad: false });
  const autosave = startAutosave();
  openHistory();
  await openOldVersion();
  type("changed old version");
  await act(async () => autosave.flush());
  expect(useFlowStore.getState().userEditedSinceLoad).toBe(false);
  expect(api.patch).not.toHaveBeenCalled();
});

it("saves the first edit of the flow when it comes while an old version is open", async () => {
  useFlowStore.setState({ userEditedSinceLoad: false });
  const autosave = startAutosave();
  openHistory();
  await openOldVersion();
  act(() =>
    applyFlowUpdate(
      {
        event: "flow_update",
        action: "set_flow",
        flow: flowOf(agent("Agent-9", "from the Assistant")),
      },
      () => {},
    ),
  );
  await act(async () => autosave.flush());
  expect(savedPrompts()).toEqual([["from the Assistant"]]);
});

it("keeps the flow, not the old version, when the save is refused", async () => {
  useAuthStore.setState({ userData: { id: "user" } as never });
  type("tomorrow");
  openHistory();
  await openOldVersion();
  (api.patch as jest.Mock).mockRejectedValue({
    response: {
      status: 409,
      data: { detail: { code: "flow_version_conflict" } },
    },
  });
  await save().catch(() => {});
  const draft = JSON.parse(localStorage.getItem("lf_draft_user_flow")!);
  expect(prompts(draft.data.nodes)).toEqual(["tomorrow", "new"]);
});

it("keeps a change that is made after going back to the current version", async () => {
  const history = openHistory();
  await openOldVersion("v1");
  await openOldVersion("v2");
  await userEvent.click(screen.getByText("Current"));
  type("tomorrow");
  history.unmount();
  expect(prompts()).toEqual(["tomorrow", "new"]);
});

it.each(["v1", "last"])(
  "doesn't load a newer flow over the old version that is open (%s)",
  async (tag) => {
    rename("Greeter");
    const history = openHistory();
    await userEvent.click(await screen.findByText(tag));
    await waitFor(() =>
      expect(useVersionPreviewStore.getState().previewId).toBe(tag),
    );
    const { nodes } = useFlowStore.getState();
    const check = await act(() => checkFlowVersion("flow", null));
    expect(check).toEqual({ outcome: "current" });
    expect(useFlowStore.getState().nodes).toEqual(nodes);
    expect(useVersionPreviewStore.getState().previewId).toBe(tag);
    history.unmount();
    const [{ data }] = useFlowStore.getState().nodes;
    expect(data.node?.display_name).toBe("Greeter");
  },
);

it.each(["flow", "another flow"])(
  "keeps a flow that is loaded while an old version is open (%s)",
  async (id) => {
    const history = openHistory();
    await openOldVersion();
    const loaded = { ...flowOf(agent("Agent-1", "loaded")), id };
    act(() => useFlowsManagerStore.getState().setCurrentFlow(loaded));
    history.unmount();
    expect(prompts()).toEqual(["loaded"]);
  },
);

it("puts the flow back after a version was restored without the history", async () => {
  (api.post as jest.Mock).mockResolvedValue({
    data: flowOf(agent("Agent-1", "restored")),
  });
  const { result } = renderHook(() => useRestoreVersion("flow"), { wrapper });
  await act(() => result.current.restore("v1"));
  const history = openHistory();
  await openOldVersion();
  history.unmount();
  expect(prompts()).toEqual(["restored"]);
});

describe("the Assistant changes the flow, not the old version that is open", () => {
  const assistant = () =>
    renderHook(() => useAssistantChat(), { wrapper }).result;
  const model = { id: "m", name: "m", provider: "p", displayName: "m" };
  const showProposal = (flow: FlowType, status?: "pending") =>
    render(
      <AssistantFlowPreview
        status={status}
        flowPreview={{
          flow: flow as never,
          name: "",
          nodeCount: 1,
          edgeCount: 0,
          graph: "",
        }}
      />,
      { wrapper },
    );

  it("leaves the preview in place when the Assistant event is rejected", async () => {
    const history = openHistory();
    await openOldVersion();
    act(() =>
      applyFlowUpdate(
        { event: "flow_update", action: "connect", edge: {} },
        () => {},
      ),
    );
    expect(prompts()).toEqual(["old v1"]);
    history.unmount();
    expect(prompts()).toEqual(["today", "new"]);
  });

  it.each([
    ["Agent-1", "Agent-2"],
    ["Agent-2", "Agent-1"],
  ])(
    "drops a late connection from %s to %s when the draft lost an endpoint",
    async (source, target) => {
      const autosave = startAutosave();
      act(() => useFlowStore.getState().deleteNode("Agent-1"));
      await act(() => autosave.flush());
      const history = openHistory();
      await openOldVersion();
      const update = jest.fn();
      act(() =>
        applyFlowUpdate(
          {
            event: "flow_update",
            action: "connect",
            edge: { id: "link", source, target },
          },
          update,
        ),
      );
      await act(() => autosave.flush());
      expect(prompts()).toEqual(["old v1"]);
      expect(update).not.toHaveBeenCalled();
      history.unmount();
      expect(useFlowStore.getState().edges).toEqual([]);
      expect(savedPrompts()).toEqual([["new"]]);
    },
  );

  it("accepts a connection to a draft node missing from the preview", async () => {
    const history = openHistory();
    await openOldVersion();
    const edge = { id: "link", source: "Agent-1", target: "Agent-2" };
    const update = jest.fn();
    act(() =>
      applyFlowUpdate(
        { event: "flow_update", action: "connect", edge },
        update,
      ),
    );
    expect(prompts()).toEqual(["today", "new"]);
    expect(useFlowStore.getState().edges).toEqual([edge]);
    expect(update.mock.calls).toEqual([["Agent-1"], ["Agent-2"]]);
    history.unmount();
  });

  it("by itself", async () => {
    const history = openHistory();
    await openOldVersion();
    act(() =>
      applyFlowUpdate(
        {
          event: "flow_update",
          action: "add_component",
          node: agent("Agent-3", "added"),
        },
        () => {},
      ),
    );
    history.unmount();
    expect(prompts()).toEqual(["today", "new", "added"]);
  });

  it("by itself, at the moment another old version arrives", async () => {
    openHistory();
    await openOldVersion("v1");
    let release = () => {};
    const pendingEntry = new Promise<void>((resolve) => {
      release = resolve;
    });
    (api.get as jest.Mock).mockImplementationOnce(async () => {
      await pendingEntry;
      return {
        data: {
          id: "v2",
          version_tag: "v2",
          data: flowOf(agent("Agent-1", "old v2")).data,
        },
      };
    });
    jest.useFakeTimers();
    try {
      fireEvent.click(screen.getByText("v2"));
      expect(api.get).toHaveBeenLastCalledWith(
        expect.stringMatching(/versions\/v2$/),
      );
      await act(async () => release());
      expect(prompts()).toEqual(["old v1"]);
      act(() =>
        applyFlowUpdate(
          {
            event: "flow_update",
            action: "add_component",
            node: agent("Agent-3", "added"),
          },
          () => {},
        ),
      );
      await act(() => jest.advanceTimersByTimeAsync(1));
      expect(prompts()).toEqual(["today", "new", "added"]);
    } finally {
      jest.useRealTimers();
    }
  });

  const proposal = () => {
    const path = "/data/nodes/0/data/node/template/system_prompt/value";
    return {
      id: "a",
      type: "edit_field" as const,
      status: "pending" as const,
      description: "",
      component_id: "Agent-1",
      component_type: "Agent",
      field: "system_prompt",
      old_value: "today",
      new_value: "accepted",
      patch: [{ op: "replace", path, value: "accepted" }],
    };
  };

  it.each(["Accept", "Accept All"])(
    "never edits a deleted component's successor with %s",
    async (button) => {
      const autosave = startAutosave();
      const onUpdateAction = jest.fn();
      const missing = proposal();
      const moved = {
        ...missing,
        id: "b",
        component_id: "Agent-2",
        new_value: "for Agent-2",
        patch: [
          {
            op: "replace",
            path: "/data/nodes/1/data/node/template/system_prompt/value",
            value: "for Agent-2",
          },
        ],
      };
      render(
        <FlowEditCarousel
          actions={[missing, moved]}
          onUpdateAction={onUpdateAction}
        />,
      );
      act(() =>
        useFlowStore
          .getState()
          .setNodes((nodes) => nodes.filter((node) => node.id !== "Agent-1")),
      );
      await act(() => autosave.flush());
      const history = openHistory();
      await openOldVersion();
      await userEvent.click(
        screen.getByRole("button", {
          name: button === "Accept" ? "Accept" : /accept all/i,
        }),
      );
      await act(() => autosave.flush());
      if (button === "Accept") expect(prompts()).toEqual(["old v1"]);
      history.unmount();
      const applySecond = button === "Accept All";
      expect(prompts()).toEqual([applySecond ? "for Agent-2" : "new"]);
      expect(savedPrompts()).toEqual(
        applySecond ? [["new"], ["for Agent-2"]] : [["new"]],
      );
      expect(onUpdateAction.mock.calls).toEqual(
        applySecond ? [["b", "applied"]] : [],
      );
    },
  );

  it("with Accept", async () => {
    const history = openHistory();
    await openOldVersion();
    const action = proposal();
    render(<FlowEditCarousel actions={[action]} onUpdateAction={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: "Accept" }));
    history.unmount();
    expect(prompts()).toEqual(["accepted", "new"]);
  });

  it.each([
    ["replace", ["proposed"]],
    ["add", ["today", "new", "proposed"]],
  ] as const)(
    "with a whole flow (%s), which Revert takes back",
    async (mode, expected) => {
      (postAssistStream as jest.Mock).mockImplementation(
        async (_request, { onFlowUpdate }) =>
          onFlowUpdate({
            event: "flow_update",
            action: "set_flow",
            flow: flowOf(agent("Agent-9", "proposed")),
          }),
      );
      const chat = assistant();
      await act(() => chat.current.handleSend("build a flow", model));
      const { id } = chat.current.messages[1];

      const history = openHistory();
      await openOldVersion();
      act(() => chat.current.handleApplyFlowProposal(id, mode));
      expect(prompts()).toEqual(expected);
      await openOldVersion();
      act(() => chat.current.handleRevertFlowProposal(id));
      history.unmount();
      expect(prompts()).toEqual(["today", "new"]);
    },
  );

  it("with a flow from an earlier message", async () => {
    const history = openHistory();
    await openOldVersion();
    showProposal(flowOf(agent("Agent-9", "proposed")));
    await userEvent.click(screen.getByRole("button", { name: /add to flow/i }));
    history.unmount();
    expect(prompts()).toEqual(["today", "new", "proposed"]);
  });

  it("and can't add a second Chat Input to it", async () => {
    const input = agent("ChatInput-1", "");
    input.data.type = "ChatInput";
    act(() => useFlowStore.getState().setNodes([input as never]));
    openHistory();
    await openOldVersion();
    showProposal(flowOf(input), "pending");
    expect(screen.getByText("Replace canvas")).toBeInTheDocument();
    expect(screen.queryByText("Add to canvas")).toBeNull();
  });

  it("with a component that it wrote", async () => {
    (api.post as jest.Mock).mockResolvedValue({
      data: { data: agent("", "written").data.node, type: "Agent" },
    });
    const chat = assistant();
    const history = openHistory();
    await openOldVersion();
    await act(() => chat.current.handleApprove("message", "code"));
    history.unmount();
    expect(prompts()).toEqual(["today", "new", "written"]);
  });
});
