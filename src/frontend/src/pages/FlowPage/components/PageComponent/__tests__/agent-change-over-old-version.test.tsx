import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type NodeChange, ReactFlowProvider } from "@xyflow/react";
import { MemoryRouter } from "react-router-dom";
import { SidebarProvider } from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import { api } from "@/controllers/API/api";
import FlowVersionSidebarContent from "@/pages/FlowPage/components/flowSidebarComponent/components/FlowVersionSidebarContent";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useTypesStore } from "@/stores/typesStore";
import type { FlowType } from "@/types/flow";
import Page from "../index";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn(), post: jest.fn() },
}));
jest.mock(
  "@/components/core/flowBuilderWelcome/flow-builder-welcome-mount",
  () => ({ FlowBuilderWelcomeMount: () => null }),
);
jest.mock("@/components/core/flowToolbarComponent", () => () => null);
// Jest can't resolve the loader's LangflowLogo.svg?react import.
jest.mock("@/customization/components/custom-loader", () => () => null);
jest.mock("@/pages/FlowPage/consts", () => ({ nodeTypes: {}, edgeTypes: {} }));
jest.mock("../MemoizedComponents", () => ({
  MemoizedBackground: () => null,
  MemoizedCanvasControls: () => null,
  MemoizedSidebarTrigger: () => null,
}));

let mockMove: (changes: NodeChange[]) => void;
jest.mock("@xyflow/react", () => ({
  ...jest.requireActual("@xyflow/react"),
  ReactFlow: ({ onNodesChange }: { onNodesChange: typeof mockMove }) => {
    mockMove = onNodesChange;
    return null;
  },
}));
jest.mock("@/controllers/API/queries/_builds", () => ({
  useGetBuildsQuery: () => ({ isFetching: false }),
}));

const agent = (prompt: string, name = "Agent") => ({
  id: "Agent-1",
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: {
    id: "Agent-1",
    type: "Agent",
    node: {
      display_name: name,
      template: { system_prompt: { value: prompt } },
      outputs: [],
    },
  },
});
const flowOf = (prompt: string) =>
  ({
    id: "flow",
    name: "Greeter",
    description: "",
    data: { nodes: [agent(prompt)], edges: [] },
  }) as unknown as FlowType;
const prompt = () => {
  const [node] = useFlowStore.getState().nodes as unknown as [
    ReturnType<typeof agent>,
  ];
  return node.data.node.template.system_prompt.value;
};

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <MemoryRouter>
    <QueryClientProvider client={new QueryClient()}>
      <TooltipProvider>
        <ReactFlowProvider>
          <SidebarProvider>{children}</SidebarProvider>
        </ReactFlowProvider>
      </TooltipProvider>
    </QueryClientProvider>
  </MemoryRouter>
);

const meetAgent = async ({ oldVersion = true } = {}) => {
  jest.useFakeTimers();
  const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
  let events: unknown[] = [];
  (api.get as jest.Mock).mockImplementation(async (url: string) => {
    if (url.endsWith("/events")) return { data: { events, settled: true } };
    if (url.endsWith("/versions/v1")) {
      return { data: { version_tag: "v1", data: flowOf("old").data } };
    }
    if (url.includes("/versions")) {
      return { data: { entries: [{ id: "v1", version_tag: "v1" }] } };
    }
    return { data: flowOf("by the agent") };
  });
  const page = render(
    <>
      <Page view setIsLoading={() => {}} />
      <FlowVersionSidebarContent flowId="flow" />
    </>,
    { wrapper },
  );
  const version = await screen.findByText("v1");
  if (oldVersion) await user.click(version);
  await act(() => jest.advanceTimersByTimeAsync(100));
  const shown = [prompt()];
  events = [{ type: "component_configured", timestamp: Date.now() / 1000 }];
  await act(() => jest.advanceTimersByTimeAsync(10_000));
  shown.push(prompt());
  page.unmount();
  return [...shown, prompt()];
};

beforeEach(() => {
  const flow = flowOf("today");
  useFlowsManagerStore.setState({ flows: [flow], autoSaving: false });
  useFlowsManagerStore.getState().setCurrentFlow(flow);
  useFlowStore.setState({ userEditedSinceLoad: true });
});
afterEach(() => jest.useRealTimers());

it("keeps unsaved changes when an agent changes the flow", async () => {
  useFlowStore.getState().setNode("Agent-1", agent("tomorrow") as never);
  expect(await meetAgent()).toEqual(["old", "old", "tomorrow"]);
});

it("shows what an agent changed when everything is saved", async () => {
  expect(await meetAgent()).toEqual(["old", "by the agent", "by the agent"]);
});

it("shows what an agent changed when no old version is open", async () => {
  useFlowStore
    .getState()
    .setNode("Agent-1", agent("today", "Agente") as never, false, undefined, {
      autoSave: false,
    });
  expect(await meetAgent({ oldVersion: false })).toEqual([
    "today",
    "by the agent",
    "by the agent",
  ]);
});

it("shows what an agent changed when only the page refreshed a component", async () => {
  useFlowStore.setState({ userEditedSinceLoad: false });
  useFlowStore
    .getState()
    .setNode("Agent-1", agent("refreshed") as never, false, undefined, {
      autoSave: false,
    });
  expect(await meetAgent()).toEqual(["old", "by the agent", "by the agent"]);
});

it("saves the keyboard move made just before opening an old version", async () => {
  jest.useFakeTimers();
  const flow = {
    ...flowOf("today"),
    endpoint_name: "greeter",
    version_token: "first",
  };
  useFlowsManagerStore.setState({
    flows: [flow],
    autoSaving: true,
    autoSavingInterval: 5000,
  });
  useFlowsManagerStore.getState().setCurrentFlow(flow);
  useTypesStore.setState({
    types: { Agent: "agent" },
    templates: { Agent: {} } as never,
  });
  useFlowStore.setState({ onFlowPage: true });
  (api.get as jest.Mock).mockImplementation(async (url: string) => {
    if (url.endsWith("/events")) return { data: { events: [], settled: true } };
    if (url.endsWith("/versions/v1"))
      return { data: { version_tag: "v1", data: flowOf("old").data } };
    return { data: { entries: [{ id: "v1", version_tag: "v1" }] } };
  });
  (api.patch as jest.Mock)
    .mockReset()
    .mockImplementation(async (_url, body) => ({ data: { ...flow, ...body } }));
  const page = render(<Page setIsLoading={() => {}} />, { wrapper });
  act(() =>
    mockMove([
      {
        type: "position",
        id: "Agent-1",
        position: { x: 10, y: 0 },
        dragging: false,
      },
    ]),
  );
  const history = render(<FlowVersionSidebarContent flowId="flow" />, {
    wrapper,
  });
  await act(() => jest.advanceTimersByTimeAsync(100));
  fireEvent.click(screen.getByText("v1"));
  await act(() => jest.advanceTimersByTimeAsync(100));
  expect(prompt()).toBe("old");
  await act(() => jest.advanceTimersByTimeAsync(900));
  history.unmount();
  expect(prompt()).toBe("today");
  expect(useFlowStore.getState().nodes[0].position.x).toBe(10);
  await act(() => jest.advanceTimersByTimeAsync(6000));
  expect(
    useFlowsManagerStore.getState().currentFlow?.data?.nodes[0].position.x,
  ).toBe(10);
  expect(api.patch).toHaveBeenCalledTimes(1);
  page.unmount();
});
