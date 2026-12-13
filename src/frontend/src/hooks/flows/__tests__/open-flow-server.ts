import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { AxiosError, type AxiosResponse } from "axios";
import { cloneDeep, isEqual, omit, pick } from "lodash";
import { createElement, type ReactNode, useEffect } from "react";
import { api } from "@/controllers/API/api";
import type { ProjectSaveResult } from "@/pages/MainPage/entities";
import useAuthStore from "@/stores/authStore";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type {
  AllNodeType,
  EdgeType,
  FlowSaveSettings,
  FlowType,
} from "@/types/flow";
import { processFlows, scapedJSONStringfy } from "@/utils/reactflowUtils";
import { saveProjectWithOpenFlow } from "../save-project-with-open-flow";
import useAutoSaveFlow from "../use-autosave-flow";
import { projectSaveReply } from "./project-save-reply";

type FlowGraph = NonNullable<FlowType["data"]>;

const mockGet = api.get as jest.Mock;
const mockPatch = api.patch as jest.Mock;
const mockPost = api.post as jest.Mock;

export const ME = { id: "user-1", username: "me" };
export const COLLEAGUE = { id: "user-2", username: "carlos" };
type Author = typeof ME;

export let server: {
  settings: FlowSaveSettings;
  nodes: AllNodeType[];
  edges: EdgeType[];
  version: number;
  by: Author;
};
let holdReply: Promise<void> | null;
let modelOptions: unknown;
export const offerModels = (options: unknown) => {
  modelOptions = options;
};
let client: QueryClient;
export const queryClientWrapper = ({ children }: { children: ReactNode }) =>
  createElement(QueryClientProvider, { client }, children);

export const overHttp = <T>(value: T): T => JSON.parse(JSON.stringify(value));
export const token = () => (server.version ? `token-${server.version}` : null);
const writtenAt = () =>
  `2026-12-10T00:00:${String(server.version).padStart(2, "0")}Z`;
export const serverFlow = (): FlowType =>
  ({
    id: "agent",
    ...server.settings,
    version_token: token(),
    updated_at: writtenAt(),
    data: {
      nodes: overHttp(server.nodes),
      edges: overHttp(server.edges),
      viewport: { x: 0, y: 0, zoom: 1 },
    },
  }) as unknown as FlowType;
export const versionState = () => ({
  version_token: token(),
  last_modified_by: server.by.id,
  last_modified_by_username: server.by.username,
  updated_at: writtenAt(),
});
export const write = (by: Author) => {
  server.version += 1;
  server.by = by;
};

export const component = (id: string, field: string, value: unknown) =>
  ({
    id,
    type: "genericNode",
    position: { x: 0, y: 0 },
    measured: { width: 320, height: 412 },
    width: 320,
    height: 412,
    data: {
      id,
      type: id.split("-")[0],
      node: {
        display_name: id,
        template: {
          [field]: { name: field, type: "str", show: true, value },
        },
      },
    },
  }) as unknown as AllNodeType;

export const componentById = (nodes: AllNodeType[], id: string) => {
  const node = nodes.find((candidate) => candidate.id === id);
  if (!node || node.type === "noteNode") {
    throw new Error(`Missing component ${id}`);
  }
  return node;
};
export const nodeData = (nodes: AllNodeType[], id: string) =>
  componentById(nodes, id).data.node;
export const fieldOf = (nodes: AllNodeType[], id: string, field: string) =>
  nodeData(nodes, id).template[field].value;
export const onCanvas = (id: string, field: string) =>
  fieldOf(useFlowStore.getState().nodes, id, field);
export const onServer = (id: string, field: string) =>
  fieldOf(server.nodes, id, field);
export const setOnServer = (id: string, field: string, value: unknown) => {
  nodeData(server.nodes, id).template[field].value = value;
};

export const addOnServer = (id: string, field: string, value: unknown) => {
  nodeData(server.nodes, id).template[field] = {
    name: field,
    list: false,
    required: false,
    readonly: false,
    type: "str",
    show: true,
    value,
  };
};
export const canvasIds = () =>
  useFlowStore.getState().nodes.map(({ id }) => id);
export const canvasEdgeIds = () =>
  useFlowStore.getState().edges.map(({ id }) => id);
export const flowReads = () =>
  mockGet.mock.calls.filter(([url]) => /\/flows\/agent$/.test(url)).length;

export const model = (provider: string, name = "gpt-4o") => [
  { name, provider, icon: provider, metadata: { tool_calling: true } },
];

export const connection = () => {
  nodeData(server.nodes, "Prompt-1").outputs = [
    { name: "prompt", display_name: "Prompt", types: ["Message"] },
  ];
  nodeData(server.nodes, "Agent-1").outputs = [];
  addOnServer("Agent-1", "input_value", "");
  nodeData(server.nodes, "Agent-1").template.input_value.input_types = [
    "Message",
  ];
  const sourceHandle = {
    dataType: "Prompt",
    id: "Prompt-1",
    name: "prompt",
    output_types: ["Message"],
  };
  const targetHandle = {
    fieldName: "input_value",
    id: "Agent-1",
    inputTypes: ["Message"],
    type: "str",
  };
  return {
    id: "e1",
    source: "Prompt-1",
    target: "Agent-1",
    sourceHandle: scapedJSONStringfy(sourceHandle),
    targetHandle: scapedJSONStringfy(targetHandle),
    data: { sourceHandle, targetHandle },
  } as unknown as EdgeType;
};

export const conflictError = (detail: unknown) =>
  new AxiosError("Conflict", "ERR_BAD_REQUEST", undefined, null, {
    status: 409,
    data: { detail },
  } as AxiosResponse);
const versionConflict = (expected: string) =>
  conflictError({
    code: "flow_version_conflict",
    expected_version_token: expected,
    current_version_token: token(),
    modified_by: server.by,
  });
const writeOn = async (expected: string, graph: FlowGraph) => {
  if (expected !== token()) throw versionConflict(expected);
  server.nodes = overHttp(graph.nodes);
  server.edges = overHttp(graph.edges);
  write(ME);
  return { data: serverFlow() };
};

export const history: Record<string, FlowGraph> = {};

function serveFlow() {
  mockGet.mockImplementation(async (url: string) => {
    if (url.endsWith("/flows/agent/version-state")) {
      return { data: { ...versionState(), settings: { ...server.settings } } };
    }
    if (url.endsWith("/flows/agent")) return { data: serverFlow() };
    throw new Error(`unexpected GET ${url}`);
  });
  mockPatch.mockImplementation(
    async (
      url: string,
      body: { data?: FlowGraph },
      config?: { headers?: Record<string, string> },
    ) => {
      if (!url.endsWith("/flows/agent")) {
        throw new Error(`unexpected PATCH ${url}`);
      }
      await new Promise((resolve) => setTimeout(resolve, 30));
      const graph =
        body.data &&
        overHttp({ nodes: body.data.nodes, edges: body.data.edges });
      if (
        graph &&
        !isEqual(graph, { nodes: server.nodes, edges: server.edges })
      ) {
        const expected = config?.headers?.["If-Match"];
        if (expected && expected !== token()) throw versionConflict(expected);
        server.nodes = graph.nodes;
        server.edges = graph.edges;
        write(ME);
      }
      Object.assign(
        server.settings,
        pick(overHttp(body), Object.keys(server.settings)),
      );
      return { data: serverFlow() };
    },
  );
  mockPost.mockImplementation(
    async (
      url: string,
      body: { data?: FlowGraph; template?: Record<string, unknown> } | null,
      config?: { headers?: Record<string, string> },
    ) => {
      const expected = config?.headers?.["If-Match"] ?? "";
      if (url.endsWith("/flows/agent/overwrite")) {
        return writeOn(expected, body!.data!);
      }
      const restore = url.match(/\/flows\/agent\/versions\/(.+)\/activate$/);
      if (restore) return writeOn(expected, history[restore[1]]);
      if (url.endsWith("/flows/agent/versions/")) return { data: {} };
      if (!url.includes("/custom_component/update")) {
        throw new Error(`unexpected POST ${url}`);
      }
      const template = omit(body?.template, [
        "_frontend_node_flow_id",
        "_frontend_node_folder_id",
        "is_refresh",
      ]) as Record<string, Record<string, unknown>>;
      template.model = { ...template.model, options: modelOptions };
      return { data: { template } };
    },
  );
}

export const holdNext = (
  method: "get" | "patch" | "post",
  url: RegExp,
  when: "before" | "after",
) => {
  const mock = { get: mockGet, patch: mockPatch, post: mockPost }[method];
  const serve = mock.getMockImplementation()!;
  let release = () => {};
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  let hold = () => {};
  const held = new Promise<void>((resolve) => {
    hold = resolve;
  });
  let taken = false;
  mock.mockImplementation(async (...args: unknown[]) => {
    if (taken || !url.test(args[0] as string)) return serve(...args);
    taken = true;
    if (when === "before") {
      hold();
      await released;
      return serve(...args);
    }
    const reply = serve(...args);
    await reply.catch(() => undefined);
    hold();
    await released;
    return reply;
  });
  return { held, release };
};

export const projectSave =
  ({
    settings = { n_messages: 7 } as Record<string, unknown>,
    compose,
    colleagueFirst,
  }: {
    settings?: Record<string, unknown>;
    compose?: () => void;
    colleagueFirst?: () => void;
  } = {}) =>
  async (): Promise<ProjectSaveResult> => {
    if (colleagueFirst) {
      colleagueFirst();
      write(COLLEAGUE);
    }
    const before = serverFlow();
    const builtOn = versionState();
    if (compose) compose();
    else {
      for (const [key, value] of Object.entries(settings)) {
        setOnServer("Agent-1", key, overHttp(value));
      }
    }
    if (isEqual(serverFlow().data, before.data)) {
      return { id: "project-1", flows_updated: 0 } as ProjectSaveResult;
    }
    write(ME);
    const reply = projectSaveReply("agent", before, serverFlow(), builtOn);
    if (holdReply) await holdReply;
    return { id: "project-1", ...reply } as ProjectSaveResult;
  };

export const apply = async (save = projectSave()) => {
  let reply: ProjectSaveResult | undefined;
  await act(async () => {
    reply = await saveProjectWithOpenFlow("project-1", save);
  });
  return reply!;
};
export const applyHeld = (save = projectSave()) => {
  let release = () => {};
  holdReply = new Promise<void>((resolve) => {
    release = resolve;
  });
  const written = server.version + 1;
  const replied = saveProjectWithOpenFlow("project-1", save);
  return {
    whileSaving: () => waitFor(() => expect(server.version).toBe(written)),
    release: async () => {
      release();
      let reply: ProjectSaveResult | undefined;
      await act(async () => {
        reply = await replied;
      });
      return reply!;
    },
  };
};

export const opened = (flow: FlowType) => {
  const fetched = cloneDeep(flow);
  processFlows([fetched]);
  const loaded = cloneDeep(fetched);
  processFlows([loaded]);
  return loaded;
};
export const load = () =>
  useFlowsManagerStore.getState().setCurrentFlow(opened(serverFlow()));

export const mountEditor = () =>
  renderHook(
    () => {
      const autoSaveFlow = useAutoSaveFlow();
      useEffect(() => {
        useFlowStore.setState({ autoSaveFlow });
      }, [autoSaveFlow]);
    },
    { wrapper: queryClientWrapper },
  );

export function openFlow({
  autosaveAfterMs = 10,
  autoSaving = true,
  raw = false,
}: {
  autosaveAfterMs?: number;
  autoSaving?: boolean;
  raw?: boolean;
} = {}) {
  useFlowsManagerStore.setState({
    flows: [serverFlow()],
    autoSavingInterval: autosaveAfterMs,
    autoSaving,
  });
  if (raw) useFlowsManagerStore.getState().setCurrentFlow(serverFlow());
  else load();
  useFlowStore.setState({ onFlowPage: true });
  return mountEditor();
}

export const typeIntoPrompt = (text: string) =>
  act(() => {
    useFlowStore
      .getState()
      .setNodes((nodes) =>
        nodes.map((node) =>
          node.id === "Prompt-1"
            ? component("Prompt-1", "template", text)
            : node,
        ),
      );
  });
export const setOnCanvas = (id: string, field: string, value: unknown) =>
  act(() => {
    useFlowStore.getState().setNode(id, (old) => {
      const edited = cloneDeep(old);
      nodeData([edited], id).template[field].value = value;
      return edited;
    });
  });
export const saveNow = () =>
  act(async () => {
    await useFlowStore.getState().autoSaveFlow?.flush();
  });
export const saveManually = () =>
  act(async () => {
    await useFlowStore
      .getState()
      .autoSaveFlow?.enqueue(undefined as never)
      .catch(() => undefined);
  });
export const editWithUndoStep = async () => {
  act(() => useFlowsManagerStore.getState().takeSnapshot());
  typeIntoPrompt("Hello");
  await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hello"));
};
export const undo = () => act(() => useFlowsManagerStore.getState().undo());
export const colleagueSaves = () => {
  setOnServer("Prompt-1", "template", "Theirs");
  write(COLLEAGUE);
};
export const savesSent = () =>
  mockPatch.mock.calls.filter(([url]) => /\/flows\/agent$/.test(url)).length;

export const noConflict = () =>
  expect(useFlowConflictStore.getState().conflict).toBeNull();

export const startOpenFlowServer = () => {
  jest.clearAllMocks();
  localStorage.clear();
  server = {
    settings: {
      name: "Agent",
      description: "",
      folder_id: "project-1",
      endpoint_name: null,
      locked: false,
    },
    nodes: [
      component("Agent-1", "n_messages", 20),
      component("Prompt-1", "template", "Hi"),
    ],
    edges: [],
    version: 1,
    by: ME,
  };
  for (const id of Object.keys(history)) delete history[id];
  holdReply = null;
  modelOptions = [];
  client = new QueryClient();
  serveFlow();
  useAuthStore.setState({ userData: ME } as never);
  useFlowConflictStore.setState({
    conflict: null,
    abandonedFlowIds: new Set(),
  });
  useFlowsManagerStore.setState({ currentFlow: undefined, currentFlowId: "" });
  useFlowStore.setState({
    autoSaveFlow: undefined,
    onFlowPage: false,
    userEditedSinceLoad: false,
    flowPool: {},
  });
};

export const stopAutosave = () => {
  useFlowStore.getState().autoSaveFlow?.cancel();
};
