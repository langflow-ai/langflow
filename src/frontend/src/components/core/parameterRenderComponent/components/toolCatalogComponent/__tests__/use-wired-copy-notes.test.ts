import { act, renderHook } from "@testing-library/react";
import useFlowStore from "@/stores/flowStore";
import type { AllNodeType, EdgeType } from "@/types/flow";
import { useWiredCopyNotes } from "../hooks/use-wired-copy-notes";
import type { CatalogRow, ToolActionRow } from "../tool-catalog.types";
import { action, row } from "./fixtures";

const wiredActions = [action("fetch_content"), action("fetch_text")];
const unticked = [action("fetch_content", false), action("fetch_text")];

const urlNode = {
  id: "url-node",
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: {
    id: "url-node",
    type: "URLComponent",
    node: { template: { tools_metadata: { value: wiredActions } } },
  },
} as unknown as AllNodeType;

const agentNode = (rows: CatalogRow[]) =>
  ({
    id: "agent",
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id: "agent",
      type: "Agent",
      node: { template: { tool_catalog: { value: rows } } },
    },
  }) as unknown as AllNodeType;

const toolsEdge = {
  id: "e",
  source: "url-node",
  target: "agent",
  data: { targetHandle: { fieldName: "tools" } },
} as unknown as EdgeType;

const setFlow = (rows: CatalogRow[], edges: EdgeType[] = [toolsEdge]) =>
  act(() =>
    useFlowStore.setState({ nodes: [urlNode, agentNode(rows)], edges }),
  );

const savedCatalog = () =>
  useFlowStore.getState().nodes.find((n) => n.id === "agent")?.data.node
    ?.template.tool_catalog.value as CatalogRow[];

describe("useWiredCopyNotes", () => {
  it("should_name_the_catalog_row_still_running_an_action_unticked_on_the_wired_node", () => {
    setFlow([row({ id: "docs", label: "Docs URL" })]);
    const { result } = renderHook(() => useWiredCopyNotes("url-node"));

    act(() => result.current.recordUntick(wiredActions, unticked));

    expect(result.current.notes).toHaveLength(1);
    expect(result.current.notes[0]).toMatchObject({
      sourceId: "url-node",
      tag: "fetch_content",
      copy: {
        kind: "catalog",
        id: "docs",
        label: "Docs URL",
        ownerNodeId: "agent",
      },
    });
  });

  it("should_turn_the_action_off_in_the_agent_row_and_drop_the_note", () => {
    setFlow([
      row({ id: "docs", label: "Docs URL" }),
      row({ id: "other", label: "Other" }),
    ]);
    const { result } = renderHook(() => useWiredCopyNotes("url-node"));
    act(() => result.current.recordUntick(wiredActions, unticked));
    expect(result.current.notes).toHaveLength(2);

    act(() => result.current.turnOffInCopy(result.current.notes[0]));

    const statuses = (r: CatalogRow) =>
      r.actions.map((a: ToolActionRow) => a.status);
    expect(statuses(savedCatalog()[0])).toEqual([false, true]);
    expect(statuses(savedCatalog()[1])).toEqual([true, true]);
    expect(result.current.notes.map((n) => n.copy.id)).toEqual(["other"]);
  });

  it("should_not_note_rows_that_are_off_of_another_type_or_on_an_unwired_agent", () => {
    setFlow([
      row({ id: "off", status: false }),
      row({ id: "search", component_type: "SearchComponent" }),
    ]);
    const { result } = renderHook(() => useWiredCopyNotes("url-node"));
    act(() => result.current.recordUntick(wiredActions, unticked));
    expect(result.current.notes).toEqual([]);

    setFlow([row({ id: "docs" })], []);
    const unwired = renderHook(() => useWiredCopyNotes("url-node"));
    act(() => unwired.result.current.recordUntick(wiredActions, unticked));
    expect(unwired.result.current.notes).toEqual([]);
  });

  it("should_do_nothing_without_a_node_or_an_owner_agent", () => {
    setFlow([row({ id: "docs" })]);
    const { result } = renderHook(() => useWiredCopyNotes(undefined));
    act(() => result.current.recordUntick(wiredActions, unticked));
    expect(result.current.notes).toEqual([]);

    const before = savedCatalog();
    act(() =>
      result.current.turnOffInCopy({
        sourceId: "url-node",
        tag: "fetch_content",
        actionName: "fetch_content",
        copy: {
          kind: "catalog",
          id: "docs",
          label: "Docs",
          componentType: "URLComponent",
          actions: [],
        },
      }),
    );
    expect(savedCatalog()).toBe(before);
  });
});
