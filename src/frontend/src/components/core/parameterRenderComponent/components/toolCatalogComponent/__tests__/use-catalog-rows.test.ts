import { act, renderHook } from "@testing-library/react";
import { useTypesStore } from "@/stores/typesStore";
import { useCatalogRows } from "../hooks/use-catalog-rows";
import { row, toolComponent } from "./fixtures";

const setup = (value: unknown) => {
  const handleOnNewValue = jest.fn();
  const hook = renderHook(() => useCatalogRows(value, handleOnNewValue));
  const lastWritten = () =>
    handleOnNewValue.mock.calls.at(-1)?.[0].value as ReturnType<typeof row>[];
  return { hook, handleOnNewValue, lastWritten };
};

describe("useCatalogRows", () => {
  beforeEach(() => {
    useTypesStore.setState({ templates: {} });
  });

  it("should_read_an_old_flow_without_catalog_as_no_rows", () => {
    const { hook } = setup(undefined);
    expect(hook.result.current.rows).toEqual([]);
  });

  it("should_append_remove_and_patch_rows_through_the_field", () => {
    const first = row();
    const { hook, lastWritten } = setup([first]);

    act(() => hook.result.current.addRow(row({ id: "row-2" })));
    expect(lastWritten().map((r) => r.id)).toEqual(["row-1", "row-2"]);

    const { hook: h2, lastWritten: written2 } = setup([first]);
    act(() => h2.result.current.updateRow("row-1", { status: false }));
    expect(written2()[0].status).toBe(false);

    const { hook: h3, lastWritten: written3 } = setup([first]);
    act(() => h3.result.current.removeRow("row-1"));
    expect(written3()).toEqual([]);
  });

  it("should_keep_both_edits_when_two_land_in_the_same_tick", () => {
    const { hook, lastWritten } = setup([row()]);
    act(() => {
      hook.result.current.updateRow("row-1", { label: "Docs" });
      hook.result.current.updateRow("row-1", (latest) => ({
        settings: { ...latest.settings, timeout: 9 },
      }));
    });
    expect(lastWritten()[0]).toMatchObject({
      label: "Docs",
      settings: { timeout: 9 },
    });
  });

  it("should_save_a_row_switched_off_tool_search_and_read_it_back", () => {
    const { hook, lastWritten } = setup([row()]);
    expect(hook.result.current.rows[0].searchable).toBe(true);

    act(() => hook.result.current.updateRow("row-1", { searchable: false }));
    const saved = lastWritten();
    expect(saved[0].searchable).toBe(false);
    expect(setup(saved).hook.result.current.rows[0].searchable).toBe(false);
  });

  it("should_not_mark_rows_unavailable_while_the_palette_is_loading", () => {
    const { hook } = setup([row({ component_type: "NoSuchComponent" })]);
    expect(hook.result.current.unavailableIds.size).toBe(0);
  });

  it("should_mark_only_rows_whose_type_is_not_installed_as_unavailable", () => {
    useTypesStore.setState({
      templates: { URLComponent: toolComponent("URL") },
    });
    const { hook } = setup([
      row(),
      row({ id: "ghost", component_type: "NoSuchComponent" }),
    ]);
    expect([...hook.result.current.unavailableIds]).toEqual(["ghost"]);
  });
});
