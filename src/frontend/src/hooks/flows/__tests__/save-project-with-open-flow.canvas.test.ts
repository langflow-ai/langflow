import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { cloneDeep } from "lodash";
import { createElement, type ReactNode } from "react";
import { api } from "@/controllers/API/api";
import { useUnsavedChanges } from "@/hooks/use-unsaved-changes";
import { CURRENT_DRAFT_ID } from "@/pages/FlowPage/components/flowSidebarComponent/components/FlowVersionSidebar/constants";
import { useFlowVersionSidebar } from "@/pages/FlowPage/components/flowSidebarComponent/components/FlowVersionSidebar/use-flow-version-sidebar";
import { refreshAllModelInputs } from "@/services/refresh-model-inputs";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { EdgeType } from "@/types/flow";
import { readConflictDraft } from "@/utils/conflict-draft";
import { scapedJSONStringfy } from "@/utils/reactflowUtils";
import { saveProjectWithOpenFlow } from "../save-project-with-open-flow";
import { queueTail } from "../save-queue";
import { checkFlowVersion } from "../use-check-flow-version";
import useSaveFlow from "../use-save-flow";
import {
  addOnServer,
  apply,
  applyHeld,
  COLLEAGUE,
  canvasEdgeIds,
  colleagueSaves,
  component,
  connection,
  editWithUndoStep,
  fieldOf,
  flowReads,
  holdNext,
  load,
  ME,
  model,
  noConflict,
  nodeData,
  offerModels,
  onCanvas,
  onServer,
  openFlow,
  projectSave,
  queryClientWrapper,
  saveManually,
  saveNow,
  server,
  setOnCanvas,
  startOpenFlowServer,
  stopAutosave,
  token,
  typeIntoPrompt,
  undo,
} from "./open-flow-server";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn(), post: jest.fn(), delete: jest.fn() },
}));

beforeEach(startOpenFlowServer);
afterEach(stopAutosave);

const rename = (id: string, name: string) =>
  act(() => {
    useFlowStore.getState().setNode(id, (old) => {
      const renamed = cloneDeep(old);
      nodeData([renamed], id).display_name = name;
      return renamed;
    });
  });
const finishRun = () =>
  act(() => {
    for (const { id } of useFlowStore.getState().nodes) {
      useFlowStore.getState().setNode(
        id,
        (old) => {
          const built = cloneDeep(old);
          nodeData([built], id).lf_version = "1.14.0";
          return built;
        },
        false,
        undefined,
        { autoSave: false },
      );
    }
  });
const setOnNode = (id: string, extra: Record<string, unknown>) =>
  act(() => {
    useFlowStore.setState({
      nodes: useFlowStore
        .getState()
        .nodes.map((node) => (node.id === id ? { ...node, ...extra } : node)),
    });
  });

const serveModel = (
  savedModel: unknown = "",
  refreshedTo = model("OpenAI", "gpt-4o-mini"),
) => {
  addOnServer("Agent-1", "model", savedModel);
  nodeData(server.nodes, "Agent-1").template.model.type = "model";
  offerModels(refreshedTo);
};
const fillInModel = async (refreshedTo = model("OpenAI", "gpt-4o-mini")) => {
  await act(() =>
    refreshAllModelInputs(undefined, { silent: true, origin: "load" }),
  );
  expect(onCanvas("Agent-1", "model")).toEqual(refreshedTo);
};

type CanvasCase = {
  serve?: () => void;
  open?: Parameters<typeof openFlow>[0];
  arrange?: () => unknown;
  settings?: Record<string, unknown>;
  kept?: number;
  check: () => unknown;
};

const filledIn = (
  savedModel: unknown,
  refreshedTo: ReturnType<typeof model>,
): CanvasCase => ({
  serve: () => serveModel(savedModel, refreshedTo),
  open: { autoSaving: false },
  arrange: async () => {
    await fillInModel(refreshedTo);
    typeIntoPrompt("Hello");
  },
  settings: { model: model("Anthropic", "claude") },
  check: () => {
    expect(onCanvas("Agent-1", "model")).toEqual(model("Anthropic", "claude"));
    expect(onCanvas("Prompt-1", "template")).toBe("Hello");
  },
});
const pickedOverFilledIn = (picked: unknown): CanvasCase => ({
  serve: () => serveModel(),
  open: { autoSaving: false },
  arrange: async () => {
    await fillInModel();
    await setOnCanvas("Agent-1", "model", picked);
  },
  settings: { model: model("Anthropic", "claude") },
  kept: 1,
  check: () => expect(onCanvas("Agent-1", "model")).toEqual(picked),
});
const afterAnEditAndARun = (next: unknown): CanvasCase => ({
  serve: () => addOnServer("Agent-1", "model", model("OpenAI")),
  arrange: async () => {
    typeIntoPrompt("Hello");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hello"));
    finishRun();
  },
  settings: { model: next },
  check: async () => {
    expect(onCanvas("Agent-1", "model")).toEqual(next);
    expect(nodeData(useFlowStore.getState().nodes, "Agent-1").lf_version).toBe(
      "1.14.0",
    );
    typeIntoPrompt("Hello again");
    await saveNow();
    noConflict();
    expect(onServer("Agent-1", "model")).toEqual(next);
  },
});
const markedByReactFlow = (extra: Record<string, unknown>): CanvasCase => ({
  arrange: async () => {
    typeIntoPrompt("Hello");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hello"));
    setOnNode("Agent-1", extra);
  },
  check: () =>
    expect(
      useFlowStore.getState().nodes.find((node) => node.id === "Agent-1"),
    ).toMatchObject(extra),
});

const CANVAS_CASES: Record<string, CanvasCase> = {
  "puts the new setting next to canvas edits already saved": {
    arrange: async () => {
      typeIntoPrompt("Hello");
      await waitFor(() =>
        expect(onServer("Prompt-1", "template")).toBe("Hello"),
      );
    },
    check: () => {
      expect(onCanvas("Prompt-1", "template")).toBe("Hello");
      expect(onServer("Agent-1", "n_messages")).toBe(7);
    },
  },
  "puts another model on the canvas after an edit and a run, and the next save keeps it":
    afterAnEditAndARun(model("OpenAI", "gpt-4.1")),
  "puts the same model from another provider on the canvas after an edit and a run":
    afterAnEditAndARun(model("Azure OpenAI")),
  "keeps canvas edits autosave has not sent yet, and saves them with the setting":
    {
      open: { autosaveAfterMs: 60_000 },
      arrange: () => typeIntoPrompt("Hello"),
      check: () => {
        expect(onCanvas("Prompt-1", "template")).toBe("Hello");
        expect(onServer("Agent-1", "n_messages")).toBe(7);
        expect(onServer("Prompt-1", "template")).toBe("Hello");
      },
    },
  "puts the new setting next to canvas edits autosave could not send": {
    open: { autoSaving: false },
    arrange: () => typeIntoPrompt("Hello"),
    check: () => expect(onCanvas("Prompt-1", "template")).toBe("Hello"),
  },
  "puts the new setting next to a component rename autosave could not send": {
    open: { autoSaving: false },
    arrange: () => rename("Prompt-1", "My prompt"),
    check: () =>
      expect(
        nodeData(useFlowStore.getState().nodes, "Prompt-1").display_name,
      ).toBe("My prompt"),
  },
  "puts the new setting next to an unsent edit on a connected flow": {
    serve: () => {
      server.edges = [connection()];
    },
    open: { autoSaving: false },
    arrange: () => setOnCanvas("Prompt-1", "template", "Hello"),
    check: () => {
      expect(onCanvas("Prompt-1", "template")).toBe("Hello");
      expect(canvasEdgeIds()).toEqual(["e1"]);
    },
  },
  "puts the new setting next to an unsent edit on a flow saved before components listed their outputs":
    {
      serve: () => {
        addOnServer("Agent-1", "input_value", "");
        nodeData(server.nodes, "Agent-1").template.input_value.input_types = [
          "Message",
        ];
        nodeData(server.nodes, "Prompt-1").base_classes = ["Message", "Text"];
        const sourceHandle = {
          baseClasses: ["Message", "Text"],
          dataType: "Prompt",
          id: "Prompt-1",
        };
        const targetHandle = {
          fieldName: "input_value",
          id: "Agent-1",
          inputTypes: ["Message"],
          type: "str",
        };
        server.edges = [
          {
            id: "e1",
            source: "Prompt-1",
            target: "Agent-1",
            sourceHandle: scapedJSONStringfy(sourceHandle),
            targetHandle: scapedJSONStringfy(targetHandle),
            data: { sourceHandle, targetHandle },
          } as unknown as EdgeType,
        ];
      },
      open: { autoSaving: false },
      arrange: () => setOnCanvas("Prompt-1", "template", "Hello"),
      check: () => expect(onCanvas("Prompt-1", "template")).toBe("Hello"),
    },
  "keeps an unsent rename of the component the setting changes": {
    open: { autoSaving: false },
    arrange: () => rename("Agent-1", "My agent"),
    check: () =>
      expect(
        nodeData(useFlowStore.getState().nodes, "Agent-1").display_name,
      ).toBe("My agent"),
  },
  "keeps an unsent edit to another input of the component the setting changes":
    {
      serve: () => addOnServer("Agent-1", "max_iterations", 15),
      open: { autoSaving: false },
      arrange: () => setOnCanvas("Agent-1", "max_iterations", 30),
      check: () => expect(onCanvas("Agent-1", "max_iterations")).toBe(30),
    },
  "keeps an unsent change to how the setting's input is shown": {
    open: { autoSaving: false },
    arrange: () =>
      act(() => {
        useFlowStore.getState().setNode("Agent-1", (old) => {
          const edited = cloneDeep(old);
          nodeData([edited], "Agent-1").template.n_messages.advanced = true;
          return edited;
        });
      }),
    check: () =>
      expect(
        nodeData(useFlowStore.getState().nodes, "Agent-1").template.n_messages,
      ).toMatchObject({ value: 7, advanced: true }),
  },
  "raises no conflict when the canvas already holds the new setting unsent": {
    open: { autoSaving: false },
    arrange: () => setOnCanvas("Agent-1", "n_messages", 7),
    check: () => expect(onCanvas("Agent-1", "n_messages")).toBe(7),
  },
  "puts a picked model over the one opening filled in an empty model, next to an unsent edit":
    filledIn("", model("OpenAI", "gpt-4o-mini")),
  "puts a picked model over the one opening switched to another provider, next to an unsent edit":
    filledIn(model("OpenAI", "gpt-4o"), model("Azure OpenAI", "gpt-4o")),
  "keeps another model picked over the one opening filled in, and counts it":
    pickedOverFilledIn(model("OpenAI", "gpt-4.1")),
  "keeps the same model from another provider picked over the one opening filled in, and counts it":
    pickedOverFilledIn(model("Azure", "gpt-4o-mini")),
  "puts the new setting on the canvas after an edit and a run": {
    arrange: async () => {
      typeIntoPrompt("Hello");
      await waitFor(() =>
        expect(onServer("Prompt-1", "template")).toBe("Hello"),
      );
      finishRun();
    },
    check: () =>
      expect(
        nodeData(useFlowStore.getState().nodes, "Agent-1").lf_version,
      ).toBe("1.14.0"),
  },
  "keeps a frozen component frozen through Apply and the next save": {
    serve: () => {
      nodeData(server.nodes, "Agent-1").frozen = true;
    },
    check: async () => {
      typeIntoPrompt("Hello");
      await saveNow();
      expect(onServer("Agent-1", "n_messages")).toBe(7);
      expect(nodeData(server.nodes, "Agent-1").frozen).toBe(true);
    },
  },
  "puts the new setting on a component React Flow measured after an edit":
    markedByReactFlow({ measured: { width: 320, height: 512 } }),
  "puts the new setting on a component React Flow selected after an edit":
    markedByReactFlow({ selected: true }),
  "keeps the new setting when an edit made before it is undone": {
    arrange: async () => {
      await editWithUndoStep();
    },
    check: async () => {
      undo();
      await saveNow();
      noConflict();
      expect(onServer("Prompt-1", "template")).toBe("Hi");
      expect(onServer("Agent-1", "n_messages")).toBe(7);
    },
  },
  "keeps the new setting when an edit undone before it is redone": {
    arrange: async () => {
      await editWithUndoStep();
      undo();
      await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hi"));
    },
    check: async () => {
      act(() => useFlowsManagerStore.getState().redo());
      await saveNow();
      noConflict();
      expect(onServer("Prompt-1", "template")).toBe("Hello");
      expect(onServer("Agent-1", "n_messages")).toBe(7);
    },
  },
  "keeps the new setting through undo after the flow is opened again": {
    arrange: async () => {
      await editWithUndoStep();
      act(load);
    },
    check: async () => {
      undo();
      await saveNow();
      noConflict();
      expect(onServer("Agent-1", "n_messages")).toBe(7);
    },
  },
  "leaves another component's input of the same name as it was, through undo": {
    serve: () => server.nodes.push(component("Memory-1", "n_messages", 20)),
    arrange: async () => {
      await editWithUndoStep();
    },
    check: async () => {
      undo();
      await saveNow();
      noConflict();
      expect(onServer("Agent-1", "n_messages")).toBe(7);
      expect(onServer("Memory-1", "n_messages")).toBe(20);
    },
  },
  "puts the new setting on a flow that has no version token yet, and guards its next save":
    {
      serve: () => {
        server.version = 0;
      },
      open: { autosaveAfterMs: 60_000 },
      arrange: () =>
        act(() => {
          useFlowStore.setState({
            nodes: useFlowStore.getState().nodes.map((node) => {
              const refreshed = cloneDeep(node);
              nodeData([refreshed], node.id).description = "Refreshed on open";
              return refreshed;
            }),
          });
        }),
      check: async () => {
        colleagueSaves();
        typeIntoPrompt("Hello");
        await saveNow();
        expect(onServer("Prompt-1", "template")).toBe("Theirs");
        expect(useFlowConflictStore.getState().conflict).toMatchObject({
          author: COLLEAGUE,
        });
      },
    },
  "leaves an unedited canvas unedited, so the next run takes a colleague's save":
    {
      check: async () => {
        colleagueSaves();
        await act(async () => {
          await checkFlowVersion("agent", ME.id);
        });
        noConflict();
        expect(onCanvas("Prompt-1", "template")).toBe("Theirs");
        expect(onCanvas("Agent-1", "n_messages")).toBe(7);
      },
    },
  "keeps a run's results on a canvas with no edits": {
    arrange: () => {
      useFlowStore.setState({
        flowPool: { "Agent-1": [{ id: "Agent-1", valid: true }] } as never,
      });
    },
    check: () =>
      expect(useFlowStore.getState().flowPool).toEqual({
        "Agent-1": [{ id: "Agent-1", valid: true }],
      }),
  },
};

describe("Applying while the flow is open on the canvas", () => {
  it.each(Object.entries(CANVAS_CASES))(
    "%s",
    async (_, { serve, open, arrange, settings, kept = 0, check }) => {
      serve?.();
      openFlow(open);
      await arrange?.();

      const reply = await apply(projectSave({ settings }));

      noConflict();
      expect(reply.fields_skipped ?? 0).toBe(kept);
      if (!settings) expect(onCanvas("Agent-1", "n_messages")).toBe(7);
      await check();
    },
  );

  it("keeps the model picked again after an Apply over the one opening filled in, without a conflict, and the next save writes it", async () => {
    serveModel();
    openFlow({ autoSaving: false });
    await fillInModel();
    await apply(projectSave({ settings: { model: model("Anthropic") } }));
    setOnCanvas("Agent-1", "model", model("OpenAI", "gpt-4o-mini"));

    const reply = await apply(
      projectSave({ settings: { model: model("Google") } }),
    );

    noConflict();
    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "model")).toEqual(
      model("OpenAI", "gpt-4o-mini"),
    );
    await saveManually();
    noConflict();
    expect(onServer("Agent-1", "model")).toEqual(
      model("OpenAI", "gpt-4o-mini"),
    );
  });

  it("puts the setting over a value opening rewrote on the canvas, when nothing was edited since", async () => {
    openFlow({ autoSaving: false });
    act(() => {
      const nodes = cloneDeep(useFlowStore.getState().nodes);
      nodeData(nodes, "Agent-1").template.n_messages.value = 12;
      useFlowStore.setState({ nodes });
    });

    const reply = await apply();

    expect(reply.fields_skipped).toBeUndefined();
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
  });

  it("keeps the canvas value of the setting it changes, without a conflict, and the next save writes it", async () => {
    openFlow({ autoSaving: false });
    setOnCanvas("Agent-1", "n_messages", 12);

    const reply = await apply();

    noConflict();
    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "n_messages")).toBe(12);
    await saveManually();
    noConflict();
    expect(onServer("Agent-1", "n_messages")).toBe(12);
  });

  it("keeps a change to the same field while its autosave is still debounced", async () => {
    openFlow({ autosaveAfterMs: 60_000 });
    setOnCanvas("Agent-1", "n_messages", 12);

    const reply = await apply();
    await saveNow();

    noConflict();
    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "n_messages")).toBe(12);
    expect(onServer("Agent-1", "n_messages")).toBe(12);
  });

  it("keeps the local setting when undoing an unrelated edit, then undoes the setting to the applied value", async () => {
    openFlow({ autoSaving: false });
    act(() => useFlowsManagerStore.getState().takeSnapshot());
    setOnCanvas("Agent-1", "n_messages", 12);
    act(() => useFlowsManagerStore.getState().takeSnapshot());
    typeIntoPrompt("Hello");

    await apply();
    undo();

    expect(onCanvas("Prompt-1", "template")).toBe("Hi");
    expect(onCanvas("Agent-1", "n_messages")).toBe(12);
    undo();
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    act(() => useFlowsManagerStore.getState().redo());
    await saveManually();
    expect(onServer("Agent-1", "n_messages")).toBe(12);
  });

  it("keeps an edit typed while the project save runs, and its autosave goes out after the merge", async () => {
    openFlow();
    const save = applyHeld();
    await save.whileSaving();
    typeIntoPrompt("Hello");
    await act(() => new Promise((resolve) => setTimeout(resolve, 60)));
    expect(onServer("Prompt-1", "template")).toBe("Hi");

    await save.release();

    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    expect(onCanvas("Prompt-1", "template")).toBe("Hello");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hello"));
    noConflict();
    expect(onServer("Agent-1", "n_messages")).toBe(7);
  });

  it("adds the values it kept to the fields the server skipped", async () => {
    openFlow({ autoSaving: false });
    setOnCanvas("Agent-1", "n_messages", 12);
    const save = projectSave();

    const reply = await apply(async () => ({
      ...(await save()),
      fields_skipped: 2,
    }));

    expect(reply.fields_skipped).toBe(3);
  });

  it("keeps the same setting typed while the project save runs, counts it, and its autosave writes it", async () => {
    openFlow();
    const save = applyHeld();
    await save.whileSaving();
    await setOnCanvas("Agent-1", "n_messages", 12);

    const reply = await save.release();

    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "n_messages")).toBe(12);
    await waitFor(() => expect(onServer("Agent-1", "n_messages")).toBe(12));
    noConflict();
  });

  it("raises no conflict for a flow opened again after the save wrote it, and keeps an edit typed since", async () => {
    openFlow({ autoSaving: false });
    const save = applyHeld();
    await save.whileSaving();
    act(load);
    typeIntoPrompt("Hello");
    const reads = flowReads();

    await save.release();

    noConflict();
    expect(flowReads()).toBe(reads);
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    expect(onCanvas("Prompt-1", "template")).toBe("Hello");
  });
});

describe("a check or a save that meets the Apply's write before its reply", () => {
  const runCheck = () =>
    act(async () => {
      await checkFlowVersion("agent", ME.id);
    });
  const saveFromHeader = () => {
    const { result } = renderHook(() => useSaveFlow(), {
      wrapper: ({ children }: { children: ReactNode }) =>
        createElement(
          QueryClientProvider,
          { client: new QueryClient() },
          children,
        ),
    });
    return act(async () => {
      await result.current().catch(() => undefined);
    });
  };

  it.each<[string, boolean, () => Promise<unknown>]>([
    ["a run's version check, next to an unsent edit", false, runCheck],
    ["the header's Save, next to an unsent edit", false, saveFromHeader],
    ["a run's version check, after an edit autosave sent", true, runCheck],
  ])(
    "raises no conflict over %s, and merges the setting",
    async (_, autoSaving, meetsTheWrite) => {
      openFlow({ autoSaving });
      typeIntoPrompt("Mine");
      if (autoSaving) await saveNow();
      const save = applyHeld();
      await save.whileSaving();
      await meetsTheWrite();

      await save.release();

      noConflict();
      expect(readConflictDraft(ME.id, "agent")).toBeNull();
      expect(onCanvas("Agent-1", "n_messages")).toBe(7);
      expect(onCanvas("Prompt-1", "template")).toBe("Mine");
      expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
        token(),
      );
      await saveManually();
      noConflict();
      expect(onServer("Prompt-1", "template")).toBe("Mine");
      expect(onServer("Agent-1", "n_messages")).toBe(7);
    },
  );
});

describe("version history previewed while the project save runs", () => {
  const serveHistory = (extraNodes: typeof server.nodes = []) => {
    const get = api.get as jest.Mock;
    const serve = get.getMockImplementation()!;
    get.mockImplementation(async (url: string) => {
      if (url.endsWith("/flows/agent/versions/")) {
        return {
          data: {
            entries: [{ id: "v1", version_tag: "v1", created_at: "" }],
            max_entries: 10,
          },
        };
      }
      if (url.endsWith("/flows/agent/versions/v1")) {
        const nodes = [
          component("Agent-1", "n_messages", 3),
          component("Prompt-1", "template", "Old"),
          ...extraNodes,
        ];
        return {
          data: { id: "v1", version_tag: "v1", data: { nodes, edges: [] } },
        };
      }
      return serve(url);
    });
  };

  const onPreview = (id: string, field: string) =>
    fieldOf(useVersionPreviewStore.getState().previewNodes ?? [], id, field);
  const previewV1 = async (history: ReturnType<typeof openHistory>) => {
    act(() => history.result.current.handleSelectEntry("v1"));
    await waitFor(() =>
      expect(useVersionPreviewStore.getState().previewId).toBe("v1"),
    );
    expect(onPreview("Prompt-1", "template")).toBe("Old");
  };
  const openHistory = () =>
    renderHook(() => useFlowVersionSidebar("agent"), {
      wrapper: queryClientWrapper,
    });
  const applyGated = () => {
    let read = () => {};
    const reading = new Promise<void>((resolve) => {
      read = resolve;
    });
    const save = projectSave();
    const replied = saveProjectWithOpenFlow("project-1", async () => {
      await reading;
      return save();
    });
    return { read, replied };
  };
  const unsaved = () => renderHook(() => useUnsavedChanges()).result.current;
  const landed = async (edit: string) => {
    noConflict();
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    expect(onCanvas("Prompt-1", "template")).toBe(edit);
    expect(onServer("Agent-1", "n_messages")).toBe(7);
    expect(onServer("Prompt-1", "template")).toBe(edit);
    expect(unsaved()).toBe(false);
    typeIntoPrompt("Later");
    await saveNow();
    noConflict();
    expect(onServer("Agent-1", "n_messages")).toBe(7);
    expect(onServer("Prompt-1", "template")).toBe("Later");
  };

  it.each([
    ["an edit saved before it", false],
    ["an edit typed while it writes", true],
  ])(
    "lands the setting and %s once history closes, and leaves the previewed version alone",
    async (_, typedWhileSaving) => {
      openFlow();
      serveHistory();
      if (!typedWhileSaving) await editWithUndoStep();
      const save = applyHeld();
      await save.whileSaving();
      if (typedWhileSaving) typeIntoPrompt("Hello");
      const history = openHistory();
      await previewV1(history);

      await save.release();
      await act(() => queueTail("agent"));
      expect(onPreview("Agent-1", "n_messages")).toBe(3);
      expect(onCanvas("Agent-1", "n_messages")).toBe(7);
      expect(onCanvas("Prompt-1", "template")).toBe("Hello");
      history.unmount();

      await landed("Hello");
    },
  );

  const browse: Record<string, (h: ReturnType<typeof openHistory>) => unknown> =
    {
      "only opens it": () => undefined,
      "previews a version": previewV1,
      "previews a version and goes back to the draft": async (history) => {
        await previewV1(history);
        act(() => history.result.current.handleSelectEntry(CURRENT_DRAFT_ID));
      },
    };

  it("returns from a preview to the adopted colleague's version with the applied setting", async () => {
    openFlow();
    serveHistory();
    colleagueSaves();
    const save = applyHeld();
    await save.whileSaving();
    const history = openHistory();
    await previewV1(history);

    await save.release();

    expect(onPreview("Prompt-1", "template")).toBe("Old");
    expect(onCanvas("Prompt-1", "template")).toBe("Theirs");
    act(() => history.result.current.handleSelectEntry(CURRENT_DRAFT_ID));
    expect(onCanvas("Prompt-1", "template")).toBe("Theirs");
    history.unmount();
    await landed("Theirs");
  });

  it("protects the editable draft, not the preview, on a colleague conflict", async () => {
    openFlow({ autoSaving: false });
    serveHistory();
    typeIntoPrompt("Mine");
    colleagueSaves();
    const save = applyHeld();
    await save.whileSaving();
    const history = openHistory();
    await previewV1(history);

    await save.release();

    expect(onPreview("Prompt-1", "template")).toBe("Old");
    expect(onCanvas("Prompt-1", "template")).toBe("Mine");
    expect(useFlowConflictStore.getState().conflict?.currentToken).toBe(
      token(),
    );
    const draft = readConflictDraft(ME.id, "agent");
    expect(
      nodeData(draft!.data!.nodes, "Prompt-1").template.template.value,
    ).toBe("Mine");
    history.unmount();
    expect(onCanvas("Prompt-1", "template")).toBe("Mine");
  });

  it("keeps Apply on the draft before and after closing history when the last version is deleted", async () => {
    openFlow();
    serveHistory();
    (api.delete as jest.Mock).mockResolvedValue({ data: {} });
    const save = applyHeld();
    await save.whileSaving();
    typeIntoPrompt("Hello");
    const history = openHistory();
    await previewV1(history);
    await save.release();
    await act(() => queueTail("agent"));
    await waitFor(() =>
      expect(history.result.current.versions).toHaveLength(1),
    );

    await act(async () => {
      history.result.current.handleDelete(history.result.current.versions![0]);
    });
    await waitFor(() =>
      expect(useVersionPreviewStore.getState().previewId).toBeNull(),
    );
    expect(onCanvas("Prompt-1", "template")).toBe("Hello");
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    history.unmount();

    await landed("Hello");
  });

  it.each(Object.keys(browse))(
    "lands the setting and an edit typed before the save read the flow, when the person %s",
    async (what) => {
      openFlow();
      serveHistory();
      const apply = applyGated();
      typeIntoPrompt("Hello");
      const history = openHistory();
      await browse[what](history);

      apply.read();
      await act(async () => {
        await apply.replied;
        await queueTail("agent");
      });
      history.unmount();

      await landed("Hello");
    },
  );

  it.each(["before", "during"])(
    "refreshes only the draft when a model request starts %s preview and finishes in it",
    async (timing) => {
      const provider = component("Model-1", "model", model("OpenAI"));
      nodeData([provider], "Model-1").template.model.type = "model";
      server.nodes.push(provider);
      openFlow();
      serveHistory([cloneDeep(provider)]);
      const save = renderHook(() => useSaveFlow(), {
        wrapper: queryClientWrapper,
      }).result.current;
      const applying = applyHeld();
      await applying.whileSaving();
      typeIntoPrompt("Typed");
      const history = openHistory();
      if (timing === "during") await previewV1(history);
      await applying.release();
      await act(() => queueTail("agent"));

      offerModels(model("Groq"));
      const reply = holdNext("post", /\/custom_component\/update/, "after");
      const refresh = refreshAllModelInputs(undefined, {
        silent: true,
        origin: "load",
      });
      await reply.held;
      if (timing === "before") await previewV1(history);
      reply.release();
      await act(() => refresh);
      expect(onCanvas("Model-1", "model")).toEqual(model("Groq"));
      expect(onPreview("Model-1", "model")).toEqual(model("OpenAI"));
      await act(() => save());
      expect(onPreview("Prompt-1", "template")).toBe("Old");
      expect(onCanvas("Prompt-1", "template")).toBe("Typed");
      history.unmount();

      await landed("Typed");
      expect(onServer("Model-1", "model")).toEqual(model("Groq"));
    },
  );

  it("sends the draft, not the preview, when a version is previewed while the version check after the merge waits", async () => {
    openFlow();
    serveHistory();
    const get = api.get as jest.Mock;
    const serve = get.getMockImplementation()!;
    let answer = () => {};
    const answered = new Promise<void>((resolve) => {
      answer = resolve;
    });
    let asked = false;
    get.mockImplementation(async (url: string) => {
      if (url.endsWith("/flows/agent/version-state") && !asked) {
        asked = true;
        await answered;
      }
      return serve(url);
    });
    const apply = applyGated();
    typeIntoPrompt("Hello");
    apply.read();
    await waitFor(() => expect(asked).toBe(true));
    const history = openHistory();
    await previewV1(history);

    answer();
    await act(async () => {
      await apply.replied;
      await queueTail("agent");
    });
    expect(onServer("Prompt-1", "template")).toBe("Hello");
    history.unmount();

    await landed("Hello");
  });
});

describe("the unsaved-changes check after an Apply", () => {
  const unsaved = () => renderHook(() => useUnsavedChanges()).result.current;

  it.each<[string, () => Promise<unknown>]>([
    ["merges into a canvas with no edits", () => apply()],
    [
      "merges into a canvas with a node selected",
      () => {
        act(() =>
          useFlowStore
            .getState()
            .onNodesChange([
              { type: "select", id: "Prompt-1", selected: true },
            ]),
        );
        return apply();
      },
    ],
    [
      "merges into a canvas that measured a node at a new size",
      () => {
        act(() =>
          useFlowStore.getState().onNodesChange([
            {
              type: "dimensions",
              id: "Prompt-1",
              dimensions: { width: 300, height: 200 },
              setAttributes: true,
            },
          ]),
        );
        return apply();
      },
    ],
    [
      "merges next to an edit autosave already sent",
      async () => {
        typeIntoPrompt("Hello");
        await waitFor(() =>
          expect(onServer("Prompt-1", "template")).toBe("Hello"),
        );
        return apply();
      },
    ],
    [
      "takes a colleague's version saved first",
      () => apply(projectSave({ colleagueFirst: colleagueSaves })),
    ],
    [
      "lands on a flow opened again after the save wrote it",
      async () => {
        const save = applyHeld();
        await save.whileSaving();
        act(load);
        return save.release();
      },
    ],
  ])("finds nothing unsaved when the Apply %s", async (_, applying) => {
    openFlow();

    await applying();

    noConflict();
    expect(unsaved()).toBe(false);
  });

  it("finds a kept edit unsaved until the next save writes it", async () => {
    openFlow({ autoSaving: false });
    setOnCanvas("Agent-1", "n_messages", 12);

    await apply();

    expect(unsaved()).toBe(true);
    await saveManually();
    expect(unsaved()).toBe(false);
  });
});
