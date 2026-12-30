import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { MemoryRouter } from "react-router-dom";
import { api } from "@/controllers/API/api";
import useAutoSaveFlow from "@/hooks/flows/use-autosave-flow";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";
import ApiModal from "../index";

jest.mock("ace-builds/src-noconflict/ext-language_tools", () => ({}));
jest.mock("ace-builds/src-noconflict/mode-python", () => ({}));
jest.mock("ace-builds/src-noconflict/theme-github", () => ({}));
jest.mock("ace-builds/src-noconflict/theme-twilight", () => ({}));
jest.mock("../codeTabs/code-tabs", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/controllers/API/api", () => ({ api: { patch: jest.fn() } }));

const flow = {
  id: "flow",
  name: "Greeter",
  description: "",
  endpoint_name: null,
  data: { nodes: [], edges: [], viewport: { x: 0, y: 0, zoom: 1 } },
} as unknown as FlowType;

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>
    <MemoryRouter>{children}</MemoryRouter>
  </QueryClientProvider>
);
const show = (component?: React.ReactNode) =>
  render(
    <>
      <ApiModal open setOpen={() => {}}>
        <button type="button">API</button>
      </ApiModal>
      {component}
    </>,
    { wrapper },
  );
const change = (description: string) =>
  useFlowStore.setState({ currentFlow: { ...flow, description } });
const saved = () =>
  (api.patch as jest.Mock).mock.calls.map(([, body]) => body.description);

beforeEach(() => {
  (api.patch as jest.Mock)
    .mockReset()
    .mockImplementation(async (_url, body) => ({ data: { ...flow, ...body } }));
  useFlowsManagerStore.setState({ flows: [flow], autoSaving: true });
  useFlowsManagerStore.getState().setCurrentFlow(flow);
});

it("finishes a delayed toolbar save before the next autosave", async () => {
  jest.useFakeTimers();
  let answer = () => {};
  (api.patch as jest.Mock).mockReturnValueOnce(
    new Promise((resolve) => {
      answer = () => resolve({ data: { ...flow, description: "first" } });
    }),
  );
  const { result } = renderHook(() => useAutoSaveFlow(), { wrapper });
  change("first");
  await act(async () => show());
  change("second");
  result.current();
  await act(() => jest.advanceTimersByTimeAsync(15_000));
  expect(saved()).toEqual(["first"]);
  await act(async () => {
    answer();
    await result.current.flush();
  });
  expect(saved()).toEqual(["first", "second"]);
  expect(useFlowsManagerStore.getState().currentFlow?.description).toBe(
    "second",
  );
});

afterEach(() => jest.useRealTimers());

describe("when the toolbar appears during an autosave", () => {
  let answer = () => {};
  beforeEach(async () => {
    jest.useFakeTimers();
    (api.patch as jest.Mock).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answer = () => resolve({ data: { ...flow, description: "first" } });
        }),
    );
    const { result } = renderHook(() => useAutoSaveFlow(), { wrapper });
    change("first");
    result.current();
    await act(async () => void result.current.flush());
    change("second");
    await act(async () => show());
    expect(saved()).toEqual(["first"]);
  });

  it("saves the latest edit after the autosave", async () => {
    await act(async () => answer());
    expect(saved()).toEqual(["first", "second"]);
  });

  it("keeps the latest edit queued even after the caller times out", async () => {
    await act(() => jest.advanceTimersByTimeAsync(9_000));
    expect(saved()).toEqual(["first"]);
    await act(() => jest.advanceTimersByTimeAsync(1_000));
    expect(saved()).toEqual(["first"]);
    await act(async () => answer());
    expect(saved()).toEqual(["first", "second"]);
    expect(useFlowsManagerStore.getState().currentFlow?.description).toBe(
      "second",
    );
  });

  it("skips the save after the user opens another flow", async () => {
    const other = { ...flow, id: "other" };
    act(() => useFlowsManagerStore.getState().setCurrentFlow(other));
    useFlowStore.setState({ currentFlow: { ...other, description: "third" } });
    await act(async () => answer());
    expect(saved()).toEqual(["first"]);
  });
});

const node = (value: string, lf_version?: string) => ({
  id: "Agent-1",
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: {
    id: "Agent-1",
    type: "Agent",
    node: {
      display_name: "Agent",
      lf_version,
      template: { prompt: { value } },
      outputs: [],
    },
  },
});

it.each([
  ["the run only set the version of Langflow", "today", false],
  ["the Assistant also changed the prompt", "tomorrow", true],
] as const)(
  "saves only edits when the toolbar returns after a run (%s)",
  async (_, prompt, shouldSave) => {
    const before = {
      ...flow,
      data: { ...flow.data, nodes: [node("today")] },
    } as unknown as FlowType;
    useFlowsManagerStore.getState().setCurrentFlow(before);
    useFlowStore.setState({ userEditedSinceLoad: true });
    useFlowStore
      .getState()
      .setNodes([node(prompt, "1.14.2")] as never, { autoSave: false });

    await act(async () => show());

    expect(api.patch).toHaveBeenCalledTimes(shouldSave ? 1 : 0);
    if (shouldSave) {
      expect(
        (api.patch as jest.Mock).mock.calls[0][1].data.nodes,
      ).toMatchObject([node(prompt, "1.14.2")]);
    }
  },
);

it("doesn't save what a component writes into the flow when the canvas appears", async () => {
  const Component = () => {
    useEffect(() => change("by a component"), []);
    return null;
  };
  await act(async () => show(<Component />));
  expect(saved()).toEqual([]);
});

it("saves a new endpoint name when its dialog closes", async () => {
  useFlowStore.setState({ nodes: [{ id: "a", data: {} }] as never });
  show();
  await userEvent.click(screen.getByTestId("endpoint-name-button"));
  await userEvent.type(screen.getByRole("textbox"), "greeter");
  await userEvent.keyboard("{Escape}");
  await waitFor(() =>
    expect(api.patch).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ endpoint_name: "greeter" }),
      expect.anything(),
    ),
  );
});

it.each([{}, { nodes: [] }, { nodes: [node("today")] }, { edges: [] }])(
  "opens a flow with missing graph arrays without saving it (%j)",
  async (data) => {
    const partial = { ...flow, data } as unknown as FlowType;
    useFlowsManagerStore.setState({ flows: [partial] });
    useFlowsManagerStore.getState().setCurrentFlow(partial);
    await act(async () => show());
    expect(api.patch).not.toHaveBeenCalled();
  },
);

describe("a graph save is still in flight", () => {
  let answer = () => {};
  let server: FlowType;
  let queue: ReturnType<typeof useAutoSaveFlow>;
  const patch = api.patch as jest.Mock;
  const selectPrompt = (prompt: string, version?: string) =>
    act(() =>
      useFlowStore
        .getState()
        .setNodes([node(prompt, version)] as never, { autoSave: false }),
    );

  const start = async (endpoint_name: string | null) => {
    server = {
      ...flow,
      endpoint_name,
      version_token: "first",
      data: { ...flow.data, nodes: [node("before")] },
    } as unknown as FlowType;
    useFlowsManagerStore.setState({ flows: [server] });
    useFlowsManagerStore.getState().setCurrentFlow(server);
    const { result } = renderHook(() => useAutoSaveFlow(), { wrapper });
    queue = result.current;
    useFlowStore.setState({ onFlowPage: true, autoSaveFlow: queue });
    const reply = new Promise<void>((resolve) => {
      answer = resolve;
    });
    patch.mockImplementation(async (_url, payload) => {
      const first = patch.mock.calls.length === 1;
      server = { ...server, ...payload };
      if (payload.data) server.version_token += "+";
      const data = server;
      if (first) await reply;
      return { data };
    });
    selectPrompt("changed");
    queue();
    await act(async () => void queue.flush());
    expect(server.version_token).toBe("first+");
  };

  afterEach(async () => {
    answer();
    await act(async () => queue.flush());
    useFlowStore.setState({ autoSaveFlow: undefined, onFlowPage: false });
  });

  it("checks again at the toolbar's turn and skips a run stamp", async () => {
    await start(null);
    selectPrompt("changed", "1.14.2");
    await act(async () => show());
    await act(async () => {
      answer();
      await queue.flush();
    });
    expect(patch).toHaveBeenCalledTimes(1);
  });

  it("saves an endpoint after the graph and keeps it on the next edit", async () => {
    await start("prior");
    show();
    await userEvent.click(screen.getByTestId("endpoint-name-button"));
    await userEvent.clear(screen.getByRole("textbox"));
    await userEvent.type(screen.getByRole("textbox"), "greeter");
    await userEvent.keyboard("{Escape}");
    const pending = patch.mock.calls.length;
    await act(async () => {
      answer();
      await queue.flush();
    });
    expect(server.endpoint_name).toBe("greeter");
    expect(useFlowStore.getState().currentFlow?.endpoint_name).toBe("greeter");
    selectPrompt("later");
    queue();
    await act(() => queue.flush());
    expect(server.endpoint_name).toBe("greeter");
    expect(server.data?.nodes).toMatchObject([node("later")]);
    expect(pending).toBe(1);
    expect(patch.mock.calls[1][1]).toEqual({ endpoint_name: "greeter" });
    expect(patch.mock.calls[2][2].headers["If-Match"]).toBe("first+");
  });
});
