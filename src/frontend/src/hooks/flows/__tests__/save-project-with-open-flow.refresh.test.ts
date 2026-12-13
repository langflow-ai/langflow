import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { cloneDeep } from "lodash";
import { createElement } from "react";
import RestoreDraftBanner from "@/components/core/flowConflict/RestoreDraftBanner";
import { refreshAllModelInputs } from "@/services/refresh-model-inputs";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { saveConflictDraft } from "@/utils/conflict-draft";
import { checkFlowVersion } from "../use-check-flow-version";
import {
  addOnServer,
  apply,
  colleagueSaves,
  fieldOf,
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
  saveManually,
  server,
  serverFlow,
  setOnCanvas,
  startOpenFlowServer,
  stopAutosave,
  token,
  typeIntoPrompt,
  undo,
} from "./open-flow-server";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn(), post: jest.fn() },
}));

beforeEach(startOpenFlowServer);
afterEach(stopAutosave);

describe("a model a refresh picked after the flow opened", () => {
  const SAVED = model("OpenAI", "gpt-4o");
  const PICKED = model("Groq", "llama-3");
  const APPLIED = model("Anthropic", "claude");
  const openWithModel = async (open: Parameters<typeof openFlow>[0] = {}) => {
    addOnServer("Agent-1", "model", SAVED);
    nodeData(server.nodes, "Agent-1").template.model.type = "model";
    offerModels(SAVED);
    openFlow(open);
    await act(() =>
      refreshAllModelInputs(undefined, { silent: true, origin: "load" }),
    );
    expect(onCanvas("Agent-1", "model")).toEqual(SAVED);
  };
  const refreshAfterProviderChange = async () => {
    offerModels([...PICKED, ...APPLIED]);
    await act(() => refreshAllModelInputs(undefined, { silent: true }));
    expect(onCanvas("Agent-1", "model")).toEqual(PICKED);
  };
  const applyModel = () => apply(projectSave({ settings: { model: APPLIED } }));

  it("takes the Apply's model with no edit since, and the next edit saves it", async () => {
    await openWithModel();
    await refreshAfterProviderChange();

    const reply = await applyModel();

    expect(reply.fields_skipped).toBeUndefined();
    expect(onCanvas("Agent-1", "model")).toEqual(APPLIED);
    typeIntoPrompt("Hello");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hello"));
    noConflict();
    expect(onServer("Agent-1", "model")).toEqual(APPLIED);
  });

  it("takes the Apply's model after an edit elsewhere, and the next edit saves it", async () => {
    await openWithModel();
    typeIntoPrompt("Hello");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Hello"));
    await refreshAfterProviderChange();

    const reply = await applyModel();

    expect(reply.fields_skipped).toBeUndefined();
    expect(onCanvas("Agent-1", "model")).toEqual(APPLIED);
    typeIntoPrompt("Again");
    await waitFor(() => expect(onServer("Prompt-1", "template")).toBe("Again"));
    noConflict();
    expect(onServer("Agent-1", "model")).toEqual(APPLIED);
  });

  it("puts the Apply's model in the canvas's copy of the flow too, after an edit and a refresh", async () => {
    await openWithModel({ autoSaving: false });
    typeIntoPrompt("Unsent");
    await refreshAfterProviderChange();

    await applyModel();

    expect(onCanvas("Agent-1", "model")).toEqual(APPLIED);
    const copy = useFlowStore.getState().currentFlow!.data!.nodes;
    expect(fieldOf(copy, "Agent-1", "model")).toEqual(APPLIED);
  });

  it("takes the Apply's model over a refresh that replaced the person's pick, and the next save keeps it", async () => {
    await openWithModel({ autoSaving: false });
    setOnCanvas("Agent-1", "model", model("OpenAI", "gpt-4.1"));
    await refreshAfterProviderChange();

    const reply = await applyModel();

    expect(reply.fields_skipped).toBeUndefined();
    expect(onCanvas("Agent-1", "model")).toEqual(APPLIED);
    await saveManually();
    expect(onServer("Agent-1", "model")).toEqual(APPLIED);
  });

  it("takes the Apply's model after the node was deleted and the delete undone, and the next save writes it", async () => {
    await openWithModel({ autoSaving: false });
    await refreshAfterProviderChange();
    act(() => useFlowsManagerStore.getState().takeSnapshot());
    act(() => useFlowStore.getState().deleteNode("Agent-1"));
    undo();
    typeIntoPrompt("Hello");

    const reply = await applyModel();

    expect(reply.fields_skipped).toBeUndefined();
    expect(onCanvas("Agent-1", "model")).toEqual(APPLIED);
    await saveManually();
    expect(onServer("Agent-1", "model")).toEqual(APPLIED);
  });

  it("keeps a model the person picked after the refresh, and counts it", async () => {
    await openWithModel({ autoSaving: false });
    await refreshAfterProviderChange();
    setOnCanvas("Agent-1", "model", model("OpenAI", "gpt-4.1"));

    const reply = await applyModel();

    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "model")).toEqual(model("OpenAI", "gpt-4.1"));
  });

  it("keeps a model the person picked when a later refresh leaves it in place, and counts it", async () => {
    const MINE = model("OpenAI", "gpt-4.1");
    await openWithModel({ autoSaving: false });
    setOnCanvas("Agent-1", "model", MINE);
    offerModels([...MINE, ...PICKED]);
    await act(() => refreshAllModelInputs(undefined, { silent: true }));
    expect(onCanvas("Agent-1", "model")).toEqual(MINE);

    const reply = await applyModel();

    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "model")).toEqual(MINE);
  });

  it("keeps the refreshed model picked by hand after a write that asks for no save moved it, and counts it", async () => {
    await openWithModel({ autoSaving: false });
    await refreshAfterProviderChange();
    act(() => {
      useFlowStore.getState().setNode(
        "Agent-1",
        (old) => {
          const fetched = cloneDeep(old);
          nodeData([fetched], "Agent-1").template.model.value = SAVED;
          return fetched;
        },
        false,
        undefined,
        { autoSave: false },
      );
    });
    setOnCanvas("Agent-1", "model", PICKED);

    const reply = await applyModel();

    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "model")).toEqual(PICKED);
  });

  it("keeps the refreshed model picked again after a save, and counts it", async () => {
    await openWithModel({ autoSaving: false });
    await refreshAfterProviderChange();
    setOnCanvas("Agent-1", "model", SAVED);
    await saveManually();
    setOnCanvas("Agent-1", "model", PICKED);

    const reply = await applyModel();

    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "model")).toEqual(PICKED);
  });

  it.each([
    [
      "a colleague's version was adopted",
      async () => {
        colleagueSaves();
        await act(async () => {
          await checkFlowVersion("agent", ME.id);
        });
      },
    ],
    ["the flow was opened again", async () => act(load)],
  ])(
    "keeps the refreshed model picked by hand after %s, and counts it",
    async (_, reopen) => {
      await openWithModel({ autoSaving: false });
      await refreshAfterProviderChange();
      await reopen();
      expect(onCanvas("Agent-1", "model")).toEqual(SAVED);
      setOnCanvas("Agent-1", "model", PICKED);

      const reply = await applyModel();

      expect(reply.fields_skipped).toBe(1);
      expect(onCanvas("Agent-1", "model")).toEqual(PICKED);
    },
  );

  it("keeps the refreshed model picked by hand after a draft was restored over it, and counts it", async () => {
    const DRAFTED = model("OpenAI", "gpt-4.1");
    await openWithModel({ autoSaving: false });
    await refreshAfterProviderChange();
    const draft = serverFlow();
    nodeData(draft.data!.nodes, "Agent-1").template.model.value = DRAFTED;
    saveConflictDraft(ME.id, draft, token(), serverFlow().data);
    render(createElement(RestoreDraftBanner, { flowId: "agent" }));
    fireEvent.click(await screen.findByTestId("restore-draft-button"));
    await waitFor(() => expect(onCanvas("Agent-1", "model")).toEqual(DRAFTED));
    setOnCanvas("Agent-1", "model", PICKED);

    const reply = await applyModel();

    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "model")).toEqual(PICKED);
  });

  it("keeps a refreshed model picked again after an Apply set an earlier one, and counts it", async () => {
    const LATER = model("Mistral", "mistral-large");
    await openWithModel({ autoSaving: false });
    await refreshAfterProviderChange();
    offerModels([...LATER, ...APPLIED]);
    await act(() => refreshAllModelInputs(undefined, { silent: true }));
    await apply(projectSave({ settings: { model: PICKED } }));
    expect(onCanvas("Agent-1", "model")).toEqual(PICKED);
    setOnCanvas("Agent-1", "model", LATER);

    const reply = await applyModel();

    expect(reply.fields_skipped).toBe(1);
    expect(onCanvas("Agent-1", "model")).toEqual(LATER);
  });
});
