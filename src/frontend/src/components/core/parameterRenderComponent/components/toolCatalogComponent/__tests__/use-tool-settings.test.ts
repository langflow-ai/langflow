import { act, renderHook } from "@testing-library/react";
import { useInitialLoad } from "@/components/core/parameterRenderComponent/components/inputGlobalComponent/hooks";
import { useTypesStore } from "@/stores/typesStore";
import { useCatalogRows } from "../hooks/use-catalog-rows";
import { useToolSettings } from "../hooks/use-tool-settings";
import { component, inputField, row } from "./fixtures";

const urlComponent = component(
  "URL",
  {
    urls: inputField({ tool_mode: true, display_name: "URLs" }),
    format: inputField({ display_name: "Format", value: "Text" }),
    api_key: inputField({
      display_name: "API Key",
      password: true,
      required: true,
      load_from_db: true,
      advanced: true,
    }),
    timeout: inputField({ type: "int", advanced: true, value: 30 }),
    llm: inputField({ type: "other" }),
    tools_metadata: inputField({ type: "tools" }),
  },
  { field_order: ["urls", "timeout", "format", "api_key"] },
);

describe("useToolSettings", () => {
  beforeEach(() => {
    useTypesStore.setState({ templates: { URLComponent: urlComponent } });
  });

  it("should_list_required_then_basic_fields_and_fold_advanced_ones", () => {
    const { result } = renderHook(() => useToolSettings(row(), jest.fn()));

    expect(result.current.basicFields.map((f) => f.name)).toEqual([
      "api_key",
      "format",
    ]);
    expect(result.current.advancedFields.map((f) => f.name)).toEqual([
      "timeout",
    ]);
  });

  it("should_never_offer_model_filled_or_connection_only_inputs", () => {
    const { result } = renderHook(() => useToolSettings(row(), jest.fn()));
    const names = [
      ...result.current.basicFields,
      ...result.current.advancedFields,
    ].map((f) => f.name);
    expect(names).not.toContain("urls");
    expect(names).not.toContain("llm");
    expect(names).not.toContain("tools_metadata");
  });

  it("should_show_saved_settings_over_component_defaults", () => {
    const { result } = renderHook(() =>
      useToolSettings(row({ settings: { timeout: 5 } }), jest.fn()),
    );
    expect(result.current.advancedFields[0].field.value).toBe(5);
    expect(result.current.basicFields[1].field.value).toBe("Text");
    expect(result.current.nodeClass?.template.timeout.value).toBe(5);
  });

  it("should_save_a_changed_value_on_top_of_the_latest_settings", () => {
    const updateRow = jest.fn();
    const saved = row({ settings: { format: "HTML" } });
    const { result } = renderHook(() => useToolSettings(saved, updateRow));

    act(() => result.current.handleSettingChange("api_key")({ value: "KEY" }));

    expect(updateRow).toHaveBeenCalledWith("row-1", expect.any(Function));
    const patch = updateRow.mock.calls[0][1];
    expect(
      patch({ ...saved, settings: { format: "HTML", timeout: 1 } }),
    ).toEqual({
      settings: { format: "HTML", timeout: 1, api_key: "KEY" },
      settings_load_from_db: [],
    });
  });

  it("should_skip_changes_without_a_value_or_with_the_saved_value", () => {
    const updateRow = jest.fn();
    const { result } = renderHook(() =>
      useToolSettings(row({ settings: { format: "HTML" } }), updateRow),
    );

    act(() => {
      result.current.handleSettingChange("format")({ value: "HTML" });
      result.current.handleSettingChange("api_key")({ password: false });
    });

    expect(updateRow).not.toHaveBeenCalled();
  });

  it("should_have_no_form_when_the_component_is_not_installed", () => {
    const { result } = renderHook(() =>
      useToolSettings(row({ component_type: "NoSuchComponent" }), jest.fn()),
    );
    expect(result.current.nodeClass).toBeUndefined();
    expect(result.current.basicFields).toEqual([]);
  });
});

describe("useToolSettings global variables (settings_load_from_db)", () => {
  const keyField = inputField({
    display_name: "API Key",
    password: true,
    load_from_db: true,
    value: "OPENAI_API_KEY",
  });
  const keyComponent = component("URL", { api_key: keyField });

  // Saved rows live in a real useCatalogRows, so reopening reads what was saved.
  const openSettings = (value: unknown) => {
    const saved: { value: unknown } = { value };
    const hook = renderHook(() => {
      const { rows, updateRow } = useCatalogRows(saved.value, (changes) => {
        saved.value = changes.value;
      });
      return useToolSettings(rows[0], updateRow);
    });
    return { hook, saved };
  };
  const apiKey = (result: { current: ReturnType<typeof useToolSettings> }) =>
    result.current.basicFields.find((f) => f.name === "api_key")!.field;

  beforeEach(() => {
    useTypesStore.setState({ templates: { URLComponent: keyComponent } });
  });

  it("should_show_an_unset_field_in_the_component_default_mode", () => {
    const { hook } = openSettings([row()]);
    expect(apiKey(hook.result)).toMatchObject({
      value: "OPENAI_API_KEY",
      load_from_db: true,
    });
  });

  it("should_keep_a_typed_key_as_a_literal_after_reopening_settings", () => {
    const first = openSettings([row()]);
    act(() =>
      first.hook.result.current.handleSettingChange("api_key")({
        value: "sk-live-123",
        load_from_db: false,
      }),
    );
    const [savedRow] = first.saved.value as ReturnType<typeof row>[];
    expect(savedRow.settings.api_key).toBe("sk-live-123");
    expect(savedRow.settings_load_from_db).toEqual([]);

    const reopened = openSettings(first.saved.value);
    const field = apiKey(reopened.hook.result);
    expect(field).toMatchObject({ value: "sk-live-123", load_from_db: false });

    // The shared widget clears a value only in variable mode when the name is
    // unknown; run its real rule with the mode the form now renders.
    const clear = jest.fn();
    renderHook(() =>
      useInitialLoad(false, field.load_from_db, true, false, null, clear),
    );
    expect(clear).not.toHaveBeenCalled();
  });

  it("should_list_a_chosen_variable_and_drop_it_when_switching_back_to_a_typed_value", () => {
    const { hook, saved } = openSettings([row()]);
    act(() =>
      hook.result.current.handleSettingChange("api_key")({
        value: "MY_KEY",
        load_from_db: true,
      }),
    );
    expect(saved.value).toEqual([
      expect.objectContaining({
        settings: { api_key: "MY_KEY" },
        settings_load_from_db: ["api_key"],
      }),
    ]);

    const reopened = openSettings(saved.value);
    expect(apiKey(reopened.hook.result)).toMatchObject({
      value: "MY_KEY",
      load_from_db: true,
    });
    act(() =>
      reopened.hook.result.current.handleSettingChange("api_key")({
        value: "sk-typed",
        load_from_db: false,
      }),
    );
    expect(reopened.saved.value).toEqual([
      expect.objectContaining({
        settings: { api_key: "sk-typed" },
        settings_load_from_db: [],
      }),
    ]);
  });

  it("should_save_a_mode_only_change_and_skip_a_repeat_of_the_saved_mode", () => {
    const updateRow = jest.fn();
    const saved = row({
      settings: { api_key: "MY_KEY" },
      settings_load_from_db: ["api_key"],
    });
    const { result } = renderHook(() => useToolSettings(saved, updateRow));

    act(() =>
      result.current.handleSettingChange("api_key")({
        value: "MY_KEY",
        load_from_db: true,
      }),
    );
    expect(updateRow).not.toHaveBeenCalled();

    act(() =>
      result.current.handleSettingChange("api_key")({ load_from_db: false }),
    );
    expect(updateRow.mock.calls[0][1](saved)).toEqual({
      settings: { api_key: "MY_KEY" },
      settings_load_from_db: [],
    });
  });
});
