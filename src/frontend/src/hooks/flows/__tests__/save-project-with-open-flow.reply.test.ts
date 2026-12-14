import { act, waitFor } from "@testing-library/react";
import axios, { AxiosError, type AxiosResponse } from "axios";
import { cloneDeep, omit } from "lodash";
import { withTransientErrorRetry } from "@/controllers/API/services/request-processor";
import type { ProjectSaveResult } from "@/pages/MainPage/entities";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type {
  AllNodeType,
  EdgeType,
  FlowGraph,
  FlowGraphChange,
  FlowType,
} from "@/types/flow";
import { cleanEdges } from "@/utils/reactflowUtils";
import { saveProjectWithOpenFlow } from "../save-project-with-open-flow";
import {
  apply,
  applyHeld,
  canvasEdgeIds,
  canvasIds,
  colleagueSaves,
  component,
  componentById,
  conflictError,
  editWithUndoStep,
  fieldOf,
  flowReads,
  holdNext,
  load,
  ME,
  noConflict,
  nodeData,
  onCanvas,
  onServer,
  opened,
  openFlow,
  overHttp,
  projectSave,
  saveNow,
  savesSent,
  server,
  setOnCanvas,
  startOpenFlowServer,
  stopAutosave,
  token,
  typeIntoPrompt,
  undo,
} from "./open-flow-server";
import { graphChange, projectSaveReply } from "./project-save-reply";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn(), post: jest.fn() },
}));

beforeEach(startOpenFlowServer);
afterEach(stopAutosave);

describe("a request that stalls while Apply holds autosave", () => {
  const originalTimeout = axios.defaults.timeout;
  const advance = (ms: number) =>
    act(async () => {
      await jest.advanceTimersByTimeAsync(ms);
    });

  beforeEach(() => {
    jest.useFakeTimers();
    axios.defaults.timeout = 2000;
    openFlow();
  });
  afterEach(() => {
    axios.defaults.timeout = originalTimeout;
    jest.useRealTimers();
  });

  it("releases autosave at the configured timeout and ignores a late reply", async () => {
    let release = () => {};
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const applying = saveProjectWithOpenFlow("project-1", async () => {
      await pending;
      return projectSave()();
    });
    const result = jest.fn();
    void applying.then(
      () => result("applied"),
      () => result("failed"),
    );
    await advance(0);
    typeIntoPrompt("Typed");
    await advance(1900);
    expect(savesSent()).toBe(0);
    await advance(200);
    const sent = savesSent();
    release();
    await advance(100);
    expect(sent).toBe(1);
    expect(result).toHaveBeenCalledWith("failed");
    expect(onServer("Prompt-1", "template")).toBe("Typed");
    expect(onCanvas("Agent-1", "n_messages")).toBe(20);
    noConflict();
  });

  it("sends the merged graph if the version check never answers", async () => {
    const check = holdNext("get", /\/version-state$/, "after");
    const applying = saveProjectWithOpenFlow("project-1", projectSave());
    await advance(0);
    await check.held;
    typeIntoPrompt("Typed");
    await advance(2100);
    const stored = onServer("Prompt-1", "template");
    check.release();
    await advance(100);
    await applying;
    expect(stored).toBe("Typed");
    expect(onServer("Agent-1", "n_messages")).toBe(7);
    noConflict();
  });

  it("does not report Applied or replace the canvas after a required flow read times out", async () => {
    const read = holdNext("get", /\/flows\/agent$/, "after");
    const applying = saveProjectWithOpenFlow(
      "project-1",
      projectSave({ colleagueFirst: colleagueSaves }),
    );
    const result = jest.fn();
    void applying.then(
      () => result("applied"),
      () => result("failed"),
    );
    await advance(0);
    await read.held;
    await advance(2100);
    read.release();
    await advance(100);
    expect(result).toHaveBeenCalledWith("failed");
    expect(onCanvas("Agent-1", "n_messages")).toBe(20);
  });
});

const composeTo = (graph: FlowGraph) => () => {
  server.nodes = overHttp(graph.nodes);
  server.edges = overHttp(graph.edges);
};

const FIXTURES: Record<
  string,
  { before: FlowGraph; after: FlowGraph; change: FlowGraphChange }
> = require("@/utils/__tests__/fixtures/flow-rewrites.json");

describe("what compose writes, from the fixture", () => {
  const withoutViewOnly = ({ nodes, edges }: FlowGraph) => ({
    nodes: nodes.map((node) => omit(node, ["measured", "selected"])),
    edges: edges.map((edge) => omit(edge, ["selected"])),
  });

  it.each(
    Object.keys(FIXTURES).flatMap((kind) => [
      [kind, "before" as const],
      [kind, "after" as const],
    ]),
  )("%s, %s the save, opens with all its connections", (kind, side) => {
    server.nodes = overHttp(FIXTURES[kind][side].nodes);
    server.edges = overHttp(FIXTURES[kind][side].edges);

    openFlow({ autoSaving: false });

    expect(canvasEdgeIds()).toEqual(
      FIXTURES[kind][side].edges.map(({ id }) => id),
    );
  });

  it.each(
    Object.keys(FIXTURES).flatMap((kind) => [
      [kind, "opened by the page"],
      [kind, "saved"],
    ]),
  )("%s on a flow %s, with no edits, lands whole", async (kind, baseline) => {
    const { before, after, change } = FIXTURES[kind];
    server.nodes = overHttp(before.nodes);
    server.edges = overHttp(before.edges);
    const asSaved = baseline === "saved";
    openFlow({ autosaveAfterMs: 60_000, raw: asSaved });
    act(() => {
      useFlowStore.setState({
        nodes: useFlowStore.getState().nodes.map((node) => ({
          ...node,
          measured: { width: 320, height: 480 },
          selected: node.id === "Agent-1",
        })),
      });
    });
    const toAfter = composeTo(after);
    const expected = asSaved
      ? after
      : (opened({ id: "agent", data: after } as FlowType).data as FlowGraph);

    const reply = await apply(projectSave({ compose: toAfter }));

    expect(graphChange(before, after)).toEqual(change);
    expect(reply.flow_rewrites?.agent.change).toEqual(change);
    const { nodes, edges } = useFlowStore.getState();
    expect(withoutViewOnly({ nodes, edges })).toEqual(
      withoutViewOnly(expected),
    );
    expect(reply.fields_skipped).toBeUndefined();
    expect(flowReads()).toBe(0);
    expect(cleanEdges(nodes, edges).brokenEdges).toEqual([]);
    noConflict();
  });

  it("leaves an edge stored without an id out of the change, as graph_change does", () => {
    const nodes = [{ id: "A" }, { id: "B" }] as unknown as AllNodeType[];
    const edge = (fields: object) =>
      ({ source: "A", target: "B", data: {}, ...fields }) as EdgeType;

    const change = graphChange(
      { nodes, edges: [edge({})] },
      {
        nodes,
        edges: [edge({ source: "B", target: "A" }), edge({ id: "e1" })],
      },
    );

    expect(change).toStrictEqual({
      nodes_added: [],
      nodes_removed: [],
      node_values: {},
      edges_added: [{ id: "e1", source: "A", target: "B", data: {} }],
      edges_removed: [],
    });
  });
});

describe("settings compose writes as components", () => {
  const agentData = (
    nodes = useFlowStore.getState().nodes,
  ): Record<string, unknown> => componentById(nodes, "Agent-1").data;
  const serveFixture = (kind: string) => {
    server.nodes = overHttp(FIXTURES[kind].before.nodes);
    server.edges = overHttp(FIXTURES[kind].before.edges);
  };

  it("puts an added tool and its connection on the canvas next to an edit typed during the save, and the next autosave sends both", async () => {
    serveFixture("tool_added");
    openFlow();
    const [edge] = FIXTURES.tool_added.change.edges_added;
    const save = applyHeld(
      projectSave({ compose: composeTo(FIXTURES.tool_added.after) }),
    );
    await save.whileSaving();
    await setOnCanvas("Agent-1", "system_prompt", "mine");

    await save.release();

    expect(canvasIds()).toEqual(["Agent-1", "RunFlow-1"]);
    expect(canvasEdgeIds()).toEqual([edge.id]);
    expect(onCanvas("Agent-1", "system_prompt")).toBe("mine");
    await waitFor(() =>
      expect(onServer("Agent-1", "system_prompt")).toBe("mine"),
    );
    noConflict();
    expect(server.nodes.map(({ id }) => id)).toEqual(["Agent-1", "RunFlow-1"]);
    expect(server.edges.map(({ id }) => id)).toEqual([edge.id]);
  });

  it("leaves a removed tool off the canvas and off every undo step", async () => {
    serveFixture("tool_removed");
    openFlow({ autoSaving: false });
    act(() => useFlowsManagerStore.getState().takeSnapshot());
    await setOnCanvas("Agent-1", "system_prompt", "mine");

    await apply(
      projectSave({ compose: composeTo(FIXTURES.tool_removed.after) }),
    );

    expect(canvasIds()).toEqual(["Agent-1"]);
    expect(canvasEdgeIds()).toEqual([]);
    expect(onCanvas("Agent-1", "system_prompt")).toBe("mine");
    undo();
    expect(canvasIds()).toEqual(["Agent-1"]);
    expect(canvasEdgeIds()).toEqual([]);
  });

  it.each([
    ["a hook", "hook_bound", "hook_bindings", "_harness_hooks"],
    ["skills", "skills_bound", "skill_bindings", "_harness_skills"],
  ])(
    "puts %s bound after an edit on the canvas, with its origin",
    async (_, kind, field, origin) => {
      serveFixture(kind);
      const after = FIXTURES[kind].after.nodes;
      openFlow({ autoSaving: false });
      await setOnCanvas("Agent-1", "system_prompt", "mine");

      const reply = await apply(
        projectSave({ compose: composeTo(FIXTURES[kind].after) }),
      );

      expect(reply.fields_skipped).toBeUndefined();
      expect(onCanvas("Agent-1", field)).toEqual(
        fieldOf(after, "Agent-1", field),
      );
      expect(agentData()[origin]).toEqual(agentData(after)[origin]);
      expect(onCanvas("Agent-1", "system_prompt")).toBe("mine");
    },
  );

  it("keeps and counts an unsent edit to the hook input, and still records the hook's origin", async () => {
    serveFixture("hook_bound");
    openFlow({ autoSaving: false });
    await setOnCanvas("Agent-1", "hook_bindings", [{ mine: true }]);

    const reply = await apply(
      projectSave({ compose: composeTo(FIXTURES.hook_bound.after) }),
    );

    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "hook_bindings")).toEqual([{ mine: true }]);
    expect(agentData()._harness_hooks).toBeDefined();
  });

  it("keeps a canvas value outside the component's inputs without counting it as a field", async () => {
    serveFixture("skills_bound");
    const after = FIXTURES.skills_bound.after.nodes;
    openFlow({ autoSaving: false });
    act(() =>
      useFlowStore.getState().setNode(
        "Agent-1",
        (old) =>
          ({
            ...old,
            data: { ...old.data, _harness_skills: ["mine"] },
          }) as unknown as typeof old,
      ),
    );

    const reply = await apply(
      projectSave({ compose: composeTo(FIXTURES.skills_bound.after) }),
    );

    expect(reply.fields_skipped).toBeUndefined();
    expect(agentData()._harness_skills).toEqual(["mine"]);
    expect(onCanvas("Agent-1", "skill_bindings")).toEqual(
      fieldOf(after, "Agent-1", "skill_bindings"),
    );
  });
});

describe("a project save that does not rewrite the open flow", () => {
  const other = {
    id: "other",
    name: "Other",
    version_token: "other-1",
    data: {
      nodes: [component("Agent-1", "n_messages", 20)],
      edges: [],
      viewport: { x: 0, y: 0, zoom: 1 },
    },
  } as unknown as FlowType;
  const otherWritten = () => {
    const written = cloneDeep(other);
    written.version_token = "other-2";
    written.updated_at = "2026-12-10T01:00:00Z";
    nodeData(written.data!.nodes, "Agent-1").template.n_messages.value = 7;
    return written;
  };
  const saveOther = async (): Promise<ProjectSaveResult> =>
    ({
      id: "project-1",
      ...projectSaveReply("other", other, otherWritten(), {
        version_token: "other-1",
        last_modified_by: ME.id,
        last_modified_by_username: ME.username,
        updated_at: null,
      }),
    }) as ProjectSaveResult;
  const withUndoStep = (flow: FlowType) => {
    act(() => useFlowsManagerStore.getState().setCurrentFlow(cloneDeep(flow)));
    act(() => useFlowsManagerStore.getState().takeSnapshot());
  };

  it("leaves the canvas alone and rewrites that flow's history", async () => {
    withUndoStep(other);
    openFlow();
    const before = useFlowStore.getState().nodes;
    useFlowStore.setState({ flowPool: { "Agent-1": [] } as never });

    await apply(saveOther);

    expect(useFlowStore.getState().nodes).toBe(before);
    expect(useFlowStore.getState().flowPool).toEqual({ "Agent-1": [] });
    act(() => useFlowsManagerStore.getState().setCurrentFlow(otherWritten()));
    undo();
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
  });

  it("rewrites the history of a flow left while the save ran", async () => {
    openFlow();
    await editWithUndoStep();
    const save = applyHeld();
    await save.whileSaving();
    act(() => useFlowsManagerStore.getState().setCurrentFlow(cloneDeep(other)));

    await save.release();
    act(load);
    undo();
    await saveNow();

    noConflict();
    expect(onServer("Prompt-1", "template")).toBe("Hi");
    expect(onServer("Agent-1", "n_messages")).toBe(7);
  });

  it("rewrites the history of a flow left before an Apply made with no flow open", async () => {
    openFlow();
    await editWithUndoStep();
    act(() => useFlowsManagerStore.getState().setCurrentFlow(undefined));

    await apply();
    act(load);
    undo();
    await saveNow();

    noConflict();
    expect(onServer("Agent-1", "n_messages")).toBe(7);
  });

  it("does not wait on the open flow's save when the project saved is another one", async () => {
    openFlow();
    const reply = holdNext("patch", /\/flows\/agent$/, "after");
    typeIntoPrompt("Mine");
    await waitFor(() => expect(savesSent()).toBe(1));

    let saved = false;
    const otherProject = saveProjectWithOpenFlow("project-2", async () => {
      saved = true;
      return { id: "project-2", flows_updated: 0 } as ProjectSaveResult;
    });
    await act(() => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(saved).toBe(true);

    reply.release();
    await act(() => otherProject);
  });

  it("settles the open flow when the reply lists it after another flow", async () => {
    openFlow();
    const save = projectSave();

    await apply(async () => {
      const mine = await save();
      const theirs = await saveOther();
      return {
        ...mine,
        flow_rewrites: { ...theirs.flow_rewrites, ...mine.flow_rewrites },
      };
    });

    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
      token(),
    );
  });

  it("checks a flow of the project opened while the save ran, and the next save goes out", async () => {
    act(() =>
      useFlowsManagerStore
        .getState()
        .setCurrentFlow({ ...cloneDeep(other), folder_id: "project-1" }),
    );
    const save = applyHeld();
    openFlow();
    await save.whileSaving();

    await save.release();
    typeIntoPrompt("Mine");
    await saveNow();

    noConflict();
    expect(onServer("Prompt-1", "template")).toBe("Mine");
    expect(onServer("Agent-1", "n_messages")).toBe(7);
  });

  it("takes the version a retried save wrote when the reply that stated it was lost", async () => {
    openFlow();
    const save = projectSave();
    let lost = true;
    const retried = withTransientErrorRetry(
      async () => {
        const reply = await save();
        if (!lost) return reply;
        lost = false;
        throw new AxiosError(
          "Gateway Timeout",
          "ERR_BAD_RESPONSE",
          undefined,
          {},
          {
            status: 504,
            data: {},
          } as AxiosResponse,
        );
      },
      1,
      0,
    );

    const reply = await apply(retried);

    expect(reply.flow_rewrites).toBeUndefined();
    noConflict();
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
      token(),
    );
  });

  it("merges nothing when the save fails, and later saves still go out", async () => {
    openFlow();
    const refused = conflictError(
      "A source or target flow changed during save.",
    );

    await act(async () => {
      await expect(
        saveProjectWithOpenFlow("project-1", () => Promise.reject(refused)),
      ).rejects.toBe(refused);
    });
    typeIntoPrompt("Hello");

    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hello"));
    expect(onCanvas("Agent-1", "n_messages")).toBe(20);
    expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
      "token-2",
    );
  });
});
