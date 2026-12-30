import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "@/controllers/API/api";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";
import useAutoSaveFlow from "../use-autosave-flow";
import useSaveFlow from "../use-save-flow";

jest.mock("@/controllers/API/api", () => ({ api: { patch: jest.fn() } }));

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>
    <MemoryRouter>{children}</MemoryRouter>
  </QueryClientProvider>
);
const node = (value: string) => ({
  id: "Agent-1",
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: {
    id: "Agent-1",
    type: "Agent",
    node: {
      display_name: "Agent",
      template: { prompt: { value } },
      outputs: [],
    },
  },
});
const original = {
  id: "flow",
  name: "Greeter",
  description: "",
  locked: false,
  version_token: "first",
  data: { nodes: [node("zero")], edges: [], viewport: { x: 0, y: 0, zoom: 1 } },
} as unknown as FlowType;
const edit = (value: string, autoSave = true) =>
  act(() =>
    useFlowStore.getState().setNodes([node(value)] as never, { autoSave }),
  );
const patch = api.patch as jest.Mock;
let server: FlowType;
let resume = () => {};

function setupDelayedSave(delay: "request" | "reply") {
  jest.useFakeTimers();
  const hold = new Promise<void>((resolve) => {
    resume = resolve;
  });
  server = original;
  useFlowsManagerStore.setState({ flows: [original], autoSaving: true });
  useFlowsManagerStore.getState().setCurrentFlow(original);
  const { result } = renderHook(() => useAutoSaveFlow(), { wrapper });
  useFlowStore.setState({ onFlowPage: true, autoSaveFlow: result.current });
  patch.mockReset().mockImplementation(async (_url, body, options) => {
    const first = patch.mock.calls.length === 1;
    if (first && delay === "request") await hold;
    if (
      body.data &&
      (server.locked || options.headers?.["If-Match"] !== server.version_token)
    ) {
      throw new Error("Graph save refused");
    }
    server = { ...server, ...body };
    if (body.data) server.version_token += "+";
    const data = server;
    if (first && delay === "reply") await hold;
    return { data };
  });
  return result.current;
}

async function delayFirstSave(delay: "request" | "reply", source = "autosave") {
  const queue = setupDelayedSave(delay);
  if (source === "rename") {
    await act(async () => {
      void queue.enqueue(
        { ...original, name: "Renamed" },
        { metadataOnly: true },
      );
    });
    expect(server.name).toBe("Renamed");
    return queue;
  }
  edit("one");
  await act(async () => {
    if (source === "toolbar") {
      queue.cancel();
      void queue.enqueue();
    } else void queue.flush();
  });
  expect(patch).toHaveBeenCalledTimes(1);
  expect(patch.mock.calls[0][1].data?.nodes).toMatchObject([node("one")]);
  expect(patch.mock.calls[0][2].headers["If-Match"]).toBe("first");
  return queue;
}

afterEach(async () => {
  await act(async () => {
    resume();
    await useFlowStore.getState().autoSaveFlow?.flush();
  });
  useFlowStore.setState({ autoSaveFlow: undefined, onFlowPage: false });
  jest.useRealTimers();
});

it("stops waiting without racing a graph write or dropping the toolbar edit", async () => {
  const queue = await delayFirstSave("reply");
  edit("two", false);
  const request = queue.enqueue().catch((error) => error);
  await act(() => jest.advanceTimersByTimeAsync(10_001));
  expect(patch).toHaveBeenCalledTimes(1);
  expect(await request).toBeInstanceOf(Error);
  resume();
  await act(() => queue.flush());
  expect(server.data?.nodes).toMatchObject([node("two")]);
});

it("never passes an edit still waiting behind a slow rename", async () => {
  const queue = await delayFirstSave("reply", "rename");
  edit("one");
  await act(async () => void queue.flush());
  const toolbar = queue.enqueue().catch((error) => error);
  await act(() => jest.advanceTimersByTimeAsync(10_001));
  expect(patch).toHaveBeenCalledTimes(1);
  expect(await toolbar).toBeInstanceOf(Error);
  edit("two");
  resume();
  await act(() => queue.flush());
  expect(server.name).toBe("Renamed");
  expect(server.data?.nodes).toMatchObject([node("two")]);
});

it.each(["autosave", "toolbar"])(
  "saves an edit before locking, even after a slow %s",
  async (source) => {
    const queue = await delayFirstSave("reply", source);
    edit("two");
    const lock = queue.enqueue(
      { ...original, locked: true },
      { metadataOnly: true },
    );
    await act(() => jest.advanceTimersByTimeAsync(10_001));
    resume();
    await act(() => lock);
    expect(server.locked).toBe(true);
    expect(server.data?.nodes).toMatchObject([node("two")]);
  },
);

it.each(["request", "reply"] as const)(
  "a rename does not release the next edit before a delayed %s",
  async (delay) => {
    const queue = await delayFirstSave(delay);
    const rename = queue.enqueue(
      { ...original, name: "Renamed" },
      { metadataOnly: true },
    );
    await act(() => jest.advanceTimersByTimeAsync(10_001));
    expect(patch).toHaveBeenCalledTimes(1);
    edit("two");
    await act(async () => void queue.flush());
    resume();
    await act(async () => {
      await rename;
      await queue.flush();
    });
    expect(server.name).toBe("Renamed");
    expect(server.data?.nodes).toMatchObject([node("two")]);
    expect(patch.mock.calls[2][2].headers["If-Match"]).toBe("first+");
  },
);

it.each(["request", "reply"] as const)(
  "keeps a rename made outside the editor queue across a delayed graph %s",
  async (delay) => {
    const queue = await delayFirstSave(delay);
    const { result } = renderHook(() => useSaveFlow(), { wrapper });
    await act(() =>
      result.current({ ...original, name: "Renamed" }, { metadataOnly: true }),
    );
    expect(server.name).toBe("Renamed");
    resume();
    await act(() => queue.flush());
    expect(server.name).toBe("Renamed");
    expect(useFlowStore.getState().currentFlow?.name).toBe("Renamed");
    expect(useFlowsManagerStore.getState().currentFlow?.name).toBe("Renamed");
    edit("two");
    await act(() => queue.flush());
    expect(server.name).toBe("Renamed");
    expect(server.data?.nodes).toMatchObject([node("two")]);
  },
);

it.each([{ locked: true }, { name: "Renamed" }])(
  "a delayed selection cannot undo a newer settings change %j",
  async (settings) => {
    const queue = setupDelayedSave("request");
    act(() =>
      useFlowStore
        .getState()
        .setNodes((nodes) =>
          nodes.map((node) => ({ ...node, selected: true })),
        ),
    );
    await act(async () => void queue.flush());
    const selectionRequests = patch.mock.calls.length;
    edit("two", false);
    const toolbar = queue.enqueue();
    const change = queue.enqueue(
      { ...original, ...settings },
      { metadataOnly: true },
    );
    await act(() => jest.advanceTimersByTimeAsync(10_001));
    await act(async () => {
      resume();
      await Promise.all([toolbar, change, queue.flush()]);
    });
    expect(server).toMatchObject(settings);
    expect(server.data?.nodes).toMatchObject([node("two")]);
    expect(selectionRequests).toBe(0);
    expect(patch).toHaveBeenCalledTimes(2);
  },
);

it.each(["request", "reply"] as const)(
  "keeps a newer description after a delayed settings %s",
  async (delay) => {
    const queue = setupDelayedSave(delay);
    const change = (description: string) =>
      useFlowStore.setState({ currentFlow: { ...original, description } });
    change("first");
    queue();
    await act(async () => void queue.flush());
    change("second");
    const toolbar = queue.enqueue().catch((error) => error);
    await act(() => jest.advanceTimersByTimeAsync(15_000));
    resume();
    await act(async () => {
      await toolbar;
      await queue.flush();
    });
    expect(server.description).toBe("second");
    expect(useFlowsManagerStore.getState().currentFlow?.description).toBe(
      "second",
    );
    expect(useFlowStore.getState().currentFlow?.description).toBe("second");
  },
);
