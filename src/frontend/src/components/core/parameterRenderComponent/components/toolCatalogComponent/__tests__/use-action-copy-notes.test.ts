import { act, renderHook } from "@testing-library/react";
import { useState } from "react";
import useFlowStore from "@/stores/flowStore";
import type { AllNodeType } from "@/types/flow";
import { useActionCopyNotes } from "../hooks/use-action-copy-notes";
import { useCatalogRows } from "../hooks/use-catalog-rows";
import type { CatalogRow, ToolCopy } from "../tool-catalog.types";
import { action, row } from "./fixtures";

const useHarness = (initial: CatalogRow[], wiredCopies: ToolCopy[] = []) => {
  const [value, setValue] = useState<unknown>(initial);
  const { rows, updateRow } = useCatalogRows(value, (changes) =>
    setValue(changes.value),
  );
  return { rows, ...useActionCopyNotes({ rows, wiredCopies, updateRow }) };
};

const docs = row({ id: "docs", label: "Docs URL" });
const news = row({ id: "news", label: "News URL" });
const untick = (r: CatalogRow, tag: string) =>
  r.actions.map((a) => (a.tags[0] === tag ? { ...a, status: false } : a));

describe("useActionCopyNotes", () => {
  it("should_name_the_other_catalog_copy_when_an_action_still_on_there_is_unticked", () => {
    const { result } = renderHook(() => useHarness([docs, news]));

    act(() =>
      result.current.commitActions("docs", untick(docs, "fetch_content")),
    );

    expect(result.current.notes).toHaveLength(1);
    expect(result.current.notes[0]).toMatchObject({
      sourceId: "docs",
      tag: "fetch_content",
      copy: { kind: "catalog", id: "news", label: "News URL" },
    });
    expect(
      result.current.rows.find((r) => r.id === "docs")?.actions[0].status,
    ).toBe(false);
  });

  it("should_turn_the_action_off_in_the_other_catalog_copy_and_drop_the_note", () => {
    const { result } = renderHook(() => useHarness([docs, news]));
    act(() =>
      result.current.commitActions("docs", untick(docs, "fetch_content")),
    );

    act(() => result.current.turnOffInCopy(result.current.notes[0]));

    const other = result.current.rows.find((r) => r.id === "news");
    expect(other?.actions.map((a) => a.status)).toEqual([false, true]);
    expect(result.current.notes).toEqual([]);
  });

  it("should_turn_the_action_off_in_a_wired_node", () => {
    const wiredNode = {
      id: "url-node",
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id: "url-node",
        type: "URLComponent",
        node: {
          display_name: "URL",
          template: {
            tools_metadata: {
              value: [action("fetch_content"), action("fetch_text")],
            },
          },
        },
      },
    } as unknown as AllNodeType;
    act(() => useFlowStore.setState({ nodes: [wiredNode], edges: [] }));
    const wired: ToolCopy = {
      kind: "wired",
      id: "url-node",
      label: "URL",
      componentType: "URLComponent",
      actions: [action("fetch_content"), action("fetch_text")],
    };
    const { result } = renderHook(() => useHarness([docs], [wired]));

    act(() =>
      result.current.commitActions("docs", untick(docs, "fetch_content")),
    );
    expect(result.current.notes[0].copy).toMatchObject({
      kind: "wired",
      label: "URL",
    });

    act(() => result.current.turnOffInCopy(result.current.notes[0]));
    const saved = useFlowStore.getState().nodes[0].data.node?.template
      .tools_metadata.value as { status: boolean }[];
    expect(saved.map((a) => a.status)).toEqual([false, true]);
  });

  it("should_not_note_copies_where_the_action_is_already_off_or_of_another_type", () => {
    const newsOff = row({
      id: "news",
      actions: [action("fetch_content", false), action("fetch_text")],
    });
    const search = row({
      id: "search",
      component_type: "SearchComponent",
      actions: [action("fetch_content")],
    });
    const { result } = renderHook(() => useHarness([docs, newsOff, search]));

    act(() =>
      result.current.commitActions("docs", untick(docs, "fetch_content")),
    );

    expect(result.current.notes).toEqual([]);
  });

  it("should_not_note_or_save_when_nothing_changed", () => {
    const onChange = jest.fn();
    const { result } = renderHook(() => {
      const { rows, updateRow } = useCatalogRows([docs, news], onChange);
      return useActionCopyNotes({ rows, wiredCopies: [], updateRow });
    });

    act(() => result.current.commitActions("docs", docs.actions));

    expect(onChange).not.toHaveBeenCalled();
    expect(result.current.notes).toEqual([]);
  });

  it("should_drop_the_note_when_dismissed_or_when_the_action_is_ticked_again", () => {
    const { result } = renderHook(() => useHarness([docs, news]));
    act(() =>
      result.current.commitActions("docs", untick(docs, "fetch_content")),
    );
    act(() => result.current.dismissNote(result.current.notes[0]));
    expect(result.current.notes).toEqual([]);

    act(() =>
      result.current.commitActions(
        "docs",
        untick(result.current.rows[0], "fetch_text"),
      ),
    );
    expect(result.current.notes.map((n) => n.tag)).toEqual(["fetch_text"]);
    const reticked = result.current.rows[0].actions.map((a) => ({
      ...a,
      status: true,
    }));
    act(() => result.current.commitActions("docs", reticked));
    expect(result.current.notes).toEqual([]);
  });
});
