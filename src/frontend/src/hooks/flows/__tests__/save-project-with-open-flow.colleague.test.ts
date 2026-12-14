import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import { cloneDeep } from "lodash";
import { createElement, type ReactNode } from "react";
import FlowSettingsComponent from "@/components/core/flowSettingsComponent";
import { api } from "@/controllers/API/api";
import { usePostOverwriteFlow } from "@/controllers/API/queries/flows/use-post-overwrite-flow";
import { useUnsavedChanges } from "@/hooks/use-unsaved-changes";
import type { ProjectSaveResult } from "@/pages/MainPage/entities";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { readConflictDraft } from "@/utils/conflict-draft";
import { diffGraphs } from "@/utils/flow-diff";
import { checkFlowVersion } from "../use-check-flow-version";
import useSaveFlow from "../use-save-flow";
import { useTakeLatestVersion } from "../use-take-latest-version";
import {
  apply,
  applyHeld,
  COLLEAGUE,
  canvasEdgeIds,
  canvasIds,
  colleagueSaves,
  component,
  connection,
  editWithUndoStep,
  fieldOf,
  holdNext,
  load,
  ME,
  noConflict,
  nodeData,
  onCanvas,
  onServer,
  openFlow,
  projectSave,
  queryClientWrapper,
  saveManually,
  saveNow,
  server,
  serverFlow,
  setOnCanvas,
  setOnServer,
  startOpenFlowServer,
  stopAutosave,
  token,
  typeIntoPrompt,
  undo,
  write,
} from "./open-flow-server";

jest.unmock("@radix-ui/react-form");

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn(), post: jest.fn() },
}));

beforeEach(startOpenFlowServer);
afterEach(stopAutosave);

const keepMine = async () => {
  const conflict = useFlowConflictStore.getState().conflict!;
  const { result } = renderHook(() => usePostOverwriteFlow(), {
    wrapper: ({ children }: { children: ReactNode }) =>
      createElement(
        QueryClientProvider,
        { client: new QueryClient() },
        children,
      ),
  });
  const { nodes, edges } = useFlowStore.getState();
  await act(() =>
    result.current.mutateAsync({
      id: "agent",
      data: { nodes, edges, viewport: { x: 0, y: 0, zoom: 1 } },
      reviewedVersionToken: conflict.currentToken!,
    }),
  );
};

const conflictWithColleague = (builtOn: string | null) => {
  const conflict = useFlowConflictStore.getState().conflict;
  expect(conflict).toMatchObject({
    author: COLLEAGUE,
    isSelf: false,
    currentToken: token(),
    expectedToken: builtOn,
  });
  expect(
    fieldOf(conflict!.theirFlow!.data!.nodes, "Agent-1", "n_messages"),
  ).toBe(7);
  const draft = readConflictDraft(ME.id, "agent");
  expect(fieldOf(draft!.data!.nodes, "Prompt-1", "template")).toBe(
    onCanvas("Prompt-1", "template"),
  );
};

const startRename = () => {
  const close = jest.fn();
  render(createElement(FlowSettingsComponent, { open: true, close }), {
    wrapper: queryClientWrapper,
  });
  const name = screen.getByTestId("input-flow-name");
  fireEvent.change(name, { target: { value: "Renamed" } });
  const submit = () =>
    fireEvent.click(screen.getByTestId("save-flow-settings"));
  return { name, submit, close };
};

describe("the open settings form during Apply", () => {
  it("keeps the typed name and refreshes the untouched description", async () => {
    openFlow();
    const applying = applyHeld();
    await applying.whileSaving();
    const form = startRename();
    server.settings.description = "Theirs";
    await applying.release();
    expect(form.name).toHaveValue("Renamed");
    expect(screen.getByTestId("input-flow-description")).toHaveValue("Theirs");
    form.submit();
    await waitFor(() => expect(form.close).toHaveBeenCalled());
    expect(server.settings).toMatchObject({
      name: "Renamed",
      description: "Theirs",
    });
  });

  it("refreshes fields returned to their original values, including empty defaults", async () => {
    Object.assign(server.settings, { description: null, locked: null });
    openFlow();
    const applying = applyHeld();
    await applying.whileSaving();
    const { name } = startRename();
    const description = screen.getByTestId("input-flow-description");
    const lock = screen.getByTestId("lock-flow-switch");
    const save = screen.getByTestId("save-flow-settings");
    fireEvent.change(name, { target: { value: "Agent" } });
    fireEvent.change(description, { target: { value: "Temporary" } });
    fireEvent.change(description, { target: { value: "" } });
    fireEvent.click(lock);
    expect(save).toBeEnabled();
    fireEvent.click(lock);
    expect(save).toBeDisabled();
    Object.assign(server.settings, {
      name: "New name",
      description: "New description",
      locked: true,
    });
    await applying.release();
    expect(name).toHaveValue("New name");
    expect(description).toHaveValue("New description");
    expect(lock).toBeChecked();
    expect(save).toBeDisabled();
  });

  it("keeps a refused rename editable through conflict resolution", async () => {
    openFlow({ autosaveAfterMs: 60_000 });
    colleagueSaves();
    server.settings.description = "Theirs";
    const applying = applyHeld();
    await applying.whileSaving();
    typeIntoPrompt("Mine");
    const form = startRename();
    form.submit();
    await applying.release();
    await saveNow();
    conflictWithColleague("token-1");
    expect(form.close).not.toHaveBeenCalled();
    expect(server.settings.name).toBe("Agent");
    const latest = renderHook(() => useTakeLatestVersion(), {
      wrapper: queryClientWrapper,
    });
    await act(async () => {
      expect(await latest.result.current.takeLatestVersion("agent")).toBe(true);
    });
    expect(form.name).toHaveValue("Renamed");
    form.submit();
    await waitFor(() => expect(form.close).toHaveBeenCalled());
    expect(server.settings).toMatchObject({
      name: "Renamed",
      description: "Theirs",
    });
    expect(onServer("Prompt-1", "template")).toBe("Theirs");
    expect(onServer("Agent-1", "n_messages")).toBe(7);
    noConflict();
  });
});

describe("flow settings that do not move the graph token", () => {
  it("writes none of the settings when a colleague's graph refuses the save", async () => {
    openFlow({ autoSaving: false });
    const live = useFlowStore.getState();
    act(() => live.setCurrentFlow({ ...live.currentFlow!, name: "Mine" }));
    typeIntoPrompt("Mine");
    colleagueSaves();
    await saveManually();
    expect(useFlowConflictStore.getState().conflict?.author).toEqual(COLLEAGUE);
    expect(server.settings.name).toBe("Agent");
  });

  it("keeps an endpoint submitted in the API modal during the version check", async () => {
    openFlow();
    server.settings.endpoint_name = "theirs";
    const save = renderHook(() => useSaveFlow(), {
      wrapper: queryClientWrapper,
    }).result.current;
    const check = holdNext("get", /\/version-state$/, "after");
    const applying = applyHeld();
    await applying.whileSaving();
    const finishing = applying.release();
    await check.held;
    const patch = holdNext("patch", /\/flows\/agent$/, "before");
    const saving = save({
      ...useFlowStore.getState().currentFlow!,
      endpoint_name: "mine",
    });
    await patch.held;
    check.release();
    await finishing;
    patch.release();
    await act(() => saving);
    expect(useFlowStore.getState().currentFlow?.endpoint_name).toBe("mine");
    typeIntoPrompt("Later");
    await saveNow();
    expect(server.settings.endpoint_name).toBe("mine");
    noConflict();
  });

  it.each([
    ["API modal", "before"],
    ["API modal", "after"],
    ["Ctrl+S", "before"],
    ["Ctrl+S", "after"],
  ])(
    "keeps the Apply and a colleague's lock when %s answers %s the version check",
    async (source, timing) => {
      openFlow({ autoSaving: source === "API modal" });
      const save = renderHook(() => useSaveFlow(), {
        wrapper: queryClientWrapper,
      }).result.current;
      const pending = holdNext("patch", /\/flows\/agent$/, "after");
      const live = useFlowStore.getState();
      if (source === "Ctrl+S") {
        act(() => live.setCurrentFlow({ ...live.currentFlow!, name: "Mine" }));
      }
      const saving = save(
        source === "API modal"
          ? { ...live.currentFlow!, endpoint_name: "mine" }
          : undefined,
      );
      await pending.held;
      server.settings.locked = true;
      server.settings.description = "Theirs";
      const check = holdNext("get", /\/version-state$/, "after");
      const applying = applyHeld();
      await applying.whileSaving();
      const finishing = applying.release();
      await check.held;
      if (timing === "after") {
        check.release();
        await finishing;
        pending.release();
        await act(() => saving);
      } else {
        pending.release();
        await saving;
        check.release();
        await finishing;
      }
      const latest = { ...server.settings, version_token: token() };
      expect(useFlowStore.getState().currentFlow).toMatchObject(latest);
      expect(useFlowsManagerStore.getState().currentFlow).toMatchObject(latest);
      typeIntoPrompt("Later");
      await saveManually();
      expect(server.settings.locked).toBe(true);
      expect(onServer("Prompt-1", "template")).toBe("Hi");
      expect(onServer("Agent-1", "n_messages")).toBe(7);
      noConflict();
    },
  );

  it.each(["before", "refetched", "during"])(
    "keeps a colleague's settings on the next autosave (%s)",
    async (when) => {
      openFlow();
      const settings = {
        name: "Renamed",
        description: "New",
        endpoint_name: "renamed",
      };
      if (when !== "during") Object.assign(server.settings, settings);
      if (when === "refetched") {
        act(() =>
          useFlowsManagerStore
            .getState()
            .setFlows([{ ...serverFlow(), data: null }]),
        );
      }
      const save = applyHeld();
      await save.whileSaving();
      if (when === "during") Object.assign(server.settings, settings);
      await save.release();
      expect(useFlowStore.getState().currentFlow).toMatchObject(settings);
      expect(useFlowsManagerStore.getState().currentFlow).toMatchObject(
        settings,
      );
      typeIntoPrompt("Later");
      await saveNow();
      expect(onServer("Prompt-1", "template")).toBe("Later");
      expect(onServer("Agent-1", "n_messages")).toBe(7);
      expect(server.settings).toMatchObject(settings);
      noConflict();
    },
  );

  it("takes a lock placed after the project wrote the flow", async () => {
    openFlow();
    const save = applyHeld();
    await save.whileSaving();
    server.settings.locked = true;
    await save.release();
    expect(useFlowStore.getState().currentFlow?.locked).toBe(true);
    expect(useFlowsManagerStore.getState().currentFlow?.locked).toBe(true);
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
  });

  it("keeps a local rename with autosave off when a colleague changed the description", async () => {
    openFlow({ autoSaving: false });
    const live = useFlowStore.getState();
    act(() => live.setCurrentFlow({ ...live.currentFlow!, name: "Mine" }));
    server.settings.description = "Theirs";
    await apply();
    expect(useFlowsManagerStore.getState().currentFlow?.name).toBe("Agent");
    await saveManually();
    expect(server.settings).toMatchObject({
      name: "Mine",
      description: "Theirs",
    });
  });

  it("keeps the submitted flow name when adopting a colleague's graph", async () => {
    openFlow({ autoSaving: false });
    const form = startRename();
    form.submit();
    await waitFor(() => expect(form.close).toHaveBeenCalled());
    expect(useFlowStore.getState().userEditedSinceLoad).toBe(false);
    server.settings.description = "Colleague's description";

    await apply(projectSave({ colleagueFirst: colleagueSaves }));

    noConflict();
    expect(onCanvas("Prompt-1", "template")).toBe("Theirs");
    expect(useFlowsManagerStore.getState().currentFlow?.name).toBe("Agent");
    expect(useFlowStore.getState().currentFlow?.name).toBe("Renamed");
    await saveManually();
    expect(server.settings).toMatchObject({
      name: "Renamed",
      description: "Colleague's description",
    });
    expect(onServer("Prompt-1", "template")).toBe("Theirs");
  });

  it("distinguishes a local rename from a header refresh with autosave off", async () => {
    openFlow({ autoSaving: false });
    const live = useFlowStore.getState();
    act(() => live.setCurrentFlow({ ...live.currentFlow!, name: "Mine" }));
    server.settings.description = "Theirs";
    act(() =>
      useFlowsManagerStore
        .getState()
        .setFlows([{ ...serverFlow(), data: null }]),
    );
    await apply();
    await saveManually();
    expect(server.settings).toMatchObject({
      name: "Mine",
      description: "Theirs",
    });
  });

  it("saves only the local rename after a header refresh and a post-Apply adoption", async () => {
    server.settings.description = "Before";
    openFlow({ autoSaving: false });
    const form = startRename();
    form.submit();
    await waitFor(() => expect(form.close).toHaveBeenCalled());
    server.settings.description = "Theirs";
    act(() =>
      useFlowsManagerStore
        .getState()
        .setFlows([{ ...serverFlow(), data: null }]),
    );
    const saving = applyHeld();
    await saving.whileSaving();
    colleagueSaves();
    await saving.release();
    await saveManually();

    noConflict();
    expect(server.settings).toMatchObject({
      name: "Renamed",
      description: "Theirs",
    });
    expect(onServer("Prompt-1", "template")).toBe("Theirs");
    expect(onServer("Agent-1", "n_messages")).toBe(7);
  });

  it("does not undo a newer settings save when the version check answers late", async () => {
    openFlow();
    const save = renderHook(() => useSaveFlow(), {
      wrapper: queryClientWrapper,
    }).result.current;
    const check = holdNext("get", /\/version-state$/, "after");
    const applying = applyHeld();
    await applying.whileSaving();
    const finishing = applying.release();
    await check.held;
    const version = token();
    await save(
      { ...useFlowStore.getState().currentFlow!, name: "Newer" },
      { metadataOnly: true },
    );
    expect(token()).toBe(version);
    check.release();
    await finishing;
    expect(useFlowsManagerStore.getState().currentFlow?.name).toBe("Newer");
    expect(useFlowStore.getState().currentFlow?.name).toBe("Newer");
    expect(server.settings.name).toBe("Newer");
  });

  it.each([false, true])(
    "does not send stale settings after a failed version check (header refreshed: %s)",
    async (refreshed) => {
      openFlow();
      server.settings.name = "Theirs";
      if (refreshed) {
        act(() =>
          useFlowsManagerStore
            .getState()
            .setFlows([{ ...serverFlow(), data: null }]),
        );
      }
      jest.mocked(api.get).mockRejectedValueOnce(new Error("offline"));
      await apply();
      typeIntoPrompt("Later");
      await saveNow();
      expect(onServer("Prompt-1", "template")).toBe("Later");
      expect(server.settings.name).toBe("Theirs");
      expect(useFlowStore.getState().currentFlow?.name).toBe("Theirs");
    },
  );

  it("keeps an empty description clean across a header refresh", async () => {
    Object.assign(server.settings, { description: null });
    openFlow();
    await apply();
    act(() =>
      useFlowsManagerStore
        .getState()
        .setFlows([{ ...serverFlow(), data: null }]),
    );
    expect(renderHook(() => useUnsavedChanges()).result.current).toBe(false);
  });

  it("keeps settings from a header fetched after the version check read the flow", async () => {
    openFlow();
    const check = holdNext("get", /\/version-state$/, "after");
    const applying = applyHeld();
    await applying.whileSaving();
    const finishing = applying.release();
    await check.held;
    server.settings.name = "Newer";
    act(() =>
      useFlowsManagerStore
        .getState()
        .setFlows([{ ...serverFlow(), data: null }]),
    );
    check.release();
    await finishing;
    expect(useFlowsManagerStore.getState().currentFlow?.name).toBe("Newer");
    expect(useFlowStore.getState().currentFlow?.name).toBe("Newer");
    expect(renderHook(() => useUnsavedChanges()).result.current).toBe(false);
  });

  it("sends only the rename from a settings form queued before the version check", async () => {
    Object.assign(server.settings, { description: null, locked: null });
    openFlow();
    const applying = applyHeld();
    await applying.whileSaving();
    const live = useFlowStore.getState();
    const renamed = live.autoSaveFlow!.enqueue(
      { ...live.currentFlow!, name: "Renamed", description: "", locked: false },
      { metadataOnly: true },
    );
    server.settings.description = "Theirs";
    await applying.release();
    await act(async () => {
      await renamed;
    });
    expect(jest.mocked(api.patch).mock.calls[0][1]).toEqual({
      name: "Renamed",
    });
    expect(server.settings).toMatchObject({
      name: "Renamed",
      description: "Theirs",
    });
    expect(onServer("Agent-1", "n_messages")).toBe(7);
    noConflict();
  });

  it("does not unlock a colleague's flow to save a queued rename", async () => {
    server.settings.locked = null;
    openFlow();
    const applying = applyHeld();
    await applying.whileSaving();
    const live = useFlowStore.getState();
    const renamed = live.autoSaveFlow!.enqueue(
      { ...live.currentFlow!, name: "Renamed", locked: false },
      { metadataOnly: true },
    );
    server.settings.locked = true;
    jest.mocked(api.patch).mockRejectedValueOnce({ response: { status: 423 } });
    const rejected = expect(renamed).rejects.toMatchObject({
      response: { status: 423 },
    });
    await applying.release();
    await rejected;
    expect(jest.mocked(api.patch).mock.calls[0][1]).toEqual({
      name: "Renamed",
    });
    expect(useFlowStore.getState().currentFlow?.locked).toBe(true);
  });
});

describe("a flow moved into the project after this tab opened it", () => {
  beforeEach(() => {
    server.settings.folder_id = "project-2";
    openFlow();
  });

  it("retries an edit refused by our own project rewrite without another keystroke", async () => {
    server.settings.folder_id = "project-1";
    const applying = applyHeld();
    await applying.whileSaving();
    typeIntoPrompt("Mine");
    await saveNow();
    expect(useFlowConflictStore.getState().conflict?.currentToken).toBe(
      token(),
    );

    await applying.release();

    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Mine"));
    expect(onServer("Agent-1", "n_messages")).toBe(7);
    expect(server.settings.folder_id).toBe("project-1");
    noConflict();
  });

  it("keeps the new setting through the next save", async () => {
    server.settings.folder_id = "project-1";
    await apply();
    typeIntoPrompt("Mine");
    await saveNow();
    noConflict();
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    expect(onServer("Prompt-1", "template")).toBe("Mine");
    expect(onServer("Agent-1", "n_messages")).toBe(7);
    expect(server.settings.folder_id).toBe("project-1");
  });

  it("keeps the new setting through undo after a saved edit", async () => {
    await editWithUndoStep();
    server.settings.folder_id = "project-1";
    await apply();
    noConflict();
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    undo();
    await saveNow();
    expect(onServer("Agent-1", "n_messages")).toBe(7);
    expect(onServer("Prompt-1", "template")).toBe("Hi");
    noConflict();
  });

  it("names the colleague whose changes the project save built on", async () => {
    await editWithUndoStep();
    server.settings.folder_id = "project-1";
    await apply(
      projectSave({
        colleagueFirst: () => setOnServer("Prompt-1", "template", "Theirs"),
      }),
    );
    expect(useFlowConflictStore.getState().conflict?.author).toEqual(COLLEAGUE);
  });
});

describe("a colleague's save before the project save read the flow", () => {
  const COLLEAGUE_SAVES: [string, () => void, () => void][] = [
    [
      "added a component",
      () => server.nodes.push(component("Tool-1", "query", "search")),
      () => expect(onCanvas("Tool-1", "query")).toBe("search"),
    ],
    [
      "renamed a component",
      () => {
        nodeData(server.nodes, "Prompt-1").display_name = "Their prompt";
      },
      () =>
        expect(
          nodeData(useFlowStore.getState().nodes, "Prompt-1").display_name,
        ).toBe("Their prompt"),
    ],
    [
      "removed a component",
      () => {
        server.nodes = server.nodes.filter(({ id }) => id !== "Prompt-1");
      },
      () => expect(canvasIds()).toEqual(["Agent-1"]),
    ],
    [
      "made a connection",
      () => {
        server.edges = [connection()];
      },
      () => expect(canvasEdgeIds()).toEqual(["e1"]),
    ],
  ];

  it.each(COLLEAGUE_SAVES)(
    "is taken when the colleague %s and the canvas has no edits",
    async (_, colleague, theirs) => {
      openFlow();

      await apply(projectSave({ colleagueFirst: colleague }));

      noConflict();
      theirs();
      expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    },
  );

  const ADOPTED: [string, () => () => Promise<ProjectSaveResult>][] = [
    [
      "the version the save wrote",
      () => projectSave({ colleagueFirst: colleagueSaves }),
    ],
    [
      "a colleague's later version",
      () => {
        const save = projectSave({ colleagueFirst: colleagueSaves });
        return async () => {
          const reply = await save();
          setOnServer("Prompt-1", "template", "Later");
          write(COLLEAGUE);
          return reply;
        };
      },
    ],
  ];

  it.each(ADOPTED)(
    "keeps the setting through undo over history from before the flow was opened again, adopting %s",
    async (_, save) => {
      openFlow();
      await editWithUndoStep();
      act(load);

      await apply(save());

      noConflict();
      const adopted = onServer("Prompt-1", "template");
      expect(onCanvas("Agent-1", "n_messages")).toBe(7);
      undo();
      await saveNow();
      noConflict();
      expect(onServer("Prompt-1", "template")).toBe(adopted);
      expect(onServer("Agent-1", "n_messages")).toBe(7);
    },
  );

  it.each(ADOPTED)(
    "keeps the adopted version when the flows list is set again after adopting %s",
    async (_, save) => {
      openFlow();
      typeIntoPrompt("Hello");
      await waitFor(() =>
        expect(onServer("Prompt-1", "template")).toBe("Hello"),
      );
      act(load);

      await apply(save());
      act(() => {
        const { flows, setFlows } = useFlowsManagerStore.getState();
        setFlows(flows!.map((flow) => ({ ...flow, a2a_enabled: true })));
      });

      expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
        token(),
      );
      typeIntoPrompt("After");
      await waitFor(() =>
        expect(onServer("Prompt-1", "template")).toBe("After"),
      );
      noConflict();
    },
  );

  it("builds the next edit on a colleague's later version the adopt took", async () => {
    openFlow();

    await apply(ADOPTED[1][1]());

    noConflict();
    expect(onCanvas("Prompt-1", "template")).toBe("Later");
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    typeIntoPrompt("Mine");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Mine"));
    noConflict();
    expect(onServer("Agent-1", "n_messages")).toBe(7);
  });

  it("cannot undo a component added after Apply wrote the setting", async () => {
    openFlow();
    await editWithUndoStep();
    act(load);
    const saving = applyHeld();
    await saving.whileSaving();
    server.nodes.push(component("Added-1", "text", "Theirs"));
    write(COLLEAGUE);
    await saving.release();

    undo();
    await saveNow();
    noConflict();
    expect(canvasIds()).toContain("Added-1");
    expect(onServer("Added-1", "text")).toBe("Theirs");
  });

  it("offers both component renames when a colleague writes before the Apply reply", async () => {
    openFlow({ autoSaving: false });
    const saving = applyHeld();
    await saving.whileSaving();
    const nodes = cloneDeep(useFlowStore.getState().nodes);
    nodeData(nodes, "Prompt-1").display_name = "My prompt";
    act(() => useFlowStore.getState().setNodes(nodes));
    nodeData(server.nodes, "Agent-1").display_name = "Their agent";
    write(COLLEAGUE);
    await saving.release();

    const conflict = useFlowConflictStore.getState().conflict;
    expect(conflict?.currentToken).toBe(token());
    const base = useFlowsManagerStore.getState().currentFlow!.data;
    expect(diffGraphs(base, useFlowStore.getState())).toContainEqual(
      expect.objectContaining({ owner: "My prompt" }),
    );
    expect(diffGraphs(base, conflict!.theirFlow!.data)).toContainEqual(
      expect.objectContaining({ owner: "Their agent" }),
    );
  });

  it("leaves undo on the version the person built on when it names the colleague", async () => {
    openFlow();
    await editWithUndoStep();
    colleagueSaves();

    await apply();

    conflictWithColleague("token-2");
    undo();
    expect(onCanvas("Prompt-1", "template")).toBe("Hi");
    expect(onCanvas("Agent-1", "n_messages")).toBe(20);
  });

  it.each(["undo", "redo"] as const)(
    "cannot %s back to the old settings after loading the colleague's version",
    async (step) => {
      openFlow();
      await editWithUndoStep();
      colleagueSaves();
      await apply();
      conflictWithColleague("token-2");
      if (step === "redo") undo();

      const latest = renderHook(() => useTakeLatestVersion(), {
        wrapper: queryClientWrapper,
      });
      await act(async () => {
        expect(await latest.result.current.takeLatestVersion("agent")).toBe(
          true,
        );
      });
      act(() => useFlowsManagerStore.getState()[step]());
      await saveNow();

      noConflict();
      expect(onCanvas("Agent-1", "n_messages")).toBe(7);
      expect(onServer("Agent-1", "n_messages")).toBe(7);
      expect(onServer("Prompt-1", "template")).toBe("Theirs");
    },
  );

  it("keeps a connection a colleague made, through the next save", async () => {
    openFlow();
    const edge = connection();

    await apply(
      projectSave({
        colleagueFirst: () => {
          server.edges = [edge];
        },
      }),
    );
    setOnCanvas("Prompt-1", "template", "Hello");
    await saveNow();

    noConflict();
    expect(onServer("Prompt-1", "template")).toBe("Hello");
    expect(server.edges).toMatchObject([{ id: "e1" }]);
  });

  it.each(COLLEAGUE_SAVES)(
    "names the colleague who %s after a canvas edit, and keeping mine is accepted",
    async (_, colleague) => {
      openFlow();
      typeIntoPrompt("Hello");
      await waitFor(() =>
        expect(onServer("Prompt-1", "template")).toBe("Hello"),
      );

      await apply(projectSave({ colleagueFirst: colleague }));

      conflictWithColleague("token-2");
      expect(onCanvas("Prompt-1", "template")).toBe("Hello");
      await keepMine();
      expect(onServer("Prompt-1", "template")).toBe("Hello");
    },
  );

  it("names a colleague who saved after canvas edits autosave already sent", async () => {
    openFlow();
    typeIntoPrompt("Hello");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hello"));
    colleagueSaves();

    await apply();

    conflictWithColleague("token-2");
    expect(onCanvas("Prompt-1", "template")).toBe("Hello");
  });

  it("names a colleague who saved before canvas edits autosave had not sent", async () => {
    openFlow({ autosaveAfterMs: 60_000 });
    typeIntoPrompt("Hello");
    colleagueSaves();

    await apply();

    conflictWithColleague("token-1");
    expect(onCanvas("Prompt-1", "template")).toBe("Hello");
  });

  it("moves a conflict an earlier check raised to the new token and keeps its author", async () => {
    openFlow({ autoSaving: false });
    typeIntoPrompt("Hello");
    colleagueSaves();
    await act(async () => {
      await checkFlowVersion("agent", ME.id);
    });
    expect(useFlowConflictStore.getState().conflict).toMatchObject({
      author: COLLEAGUE,
      currentToken: "token-2",
    });

    await apply();

    expect(token()).toBe("token-3");
    conflictWithColleague("token-1");
    await keepMine();
    expect(onServer("Prompt-1", "template")).toBe("Hello");
  });

  it("moves a conflict an earlier check raised past a colleague's later save", async () => {
    openFlow({ autoSaving: false });
    typeIntoPrompt("Hello");
    colleagueSaves();
    await act(async () => {
      await checkFlowVersion("agent", ME.id);
    });
    setOnServer("Prompt-1", "template", "Theirs again");
    write(COLLEAGUE);

    await apply();

    conflictWithColleague("token-1");
    await keepMine();
    expect(onServer("Prompt-1", "template")).toBe("Hello");
  });

  it("names a colleague who saved first when a run's version check met the save next to an unsent edit", async () => {
    openFlow({ autoSaving: false });
    typeIntoPrompt("Hello");
    const save = applyHeld(projectSave({ colleagueFirst: colleagueSaves }));
    await waitFor(() => expect(onServer("Agent-1", "n_messages")).toBe(7));
    await act(async () => {
      await checkFlowVersion("agent", ME.id);
    });

    await save.release();

    conflictWithColleague("token-1");
    expect(onCanvas("Prompt-1", "template")).toBe("Hello");
  });
});

describe("a colleague's save after the project save wrote, before its reply", () => {
  it("is taken, and the next edit builds on it", async () => {
    openFlow();
    const save = projectSave();

    await apply(async () => {
      const reply = await save();
      colleagueSaves();
      return reply;
    });

    noConflict();
    expect(onCanvas("Prompt-1", "template")).toBe("Theirs");
    expect(onCanvas("Agent-1", "n_messages")).toBe(7);
    typeIntoPrompt("Mine");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Mine"));
    noConflict();
    expect(onServer("Agent-1", "n_messages")).toBe(7);
  });

  it("names the colleague when a run's check met their save, and keeping mine is accepted", async () => {
    openFlow({ autoSaving: false });
    typeIntoPrompt("Hello");
    const save = applyHeld();
    await save.whileSaving();
    colleagueSaves();
    await act(async () => {
      await checkFlowVersion("agent", ME.id);
    });

    await save.release();

    conflictWithColleague("token-1");
    await keepMine();
    expect(onServer("Prompt-1", "template")).toBe("Hello");
  });
});
