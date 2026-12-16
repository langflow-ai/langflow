import type { APIClassType, InputFieldType } from "@/types/api";
import { parseActions, parseCatalogRows } from "../helpers/parsing";
import { isCatalogCandidate, isSettingsField } from "../helpers/validation";

const field = (overrides: Partial<InputFieldType> = {}): InputFieldType => ({
  type: "str",
  required: false,
  list: false,
  show: true,
  readonly: false,
  ...overrides,
});

const component = (template: Record<string, unknown>, extra = {}) =>
  ({
    display_name: "C",
    description: "",
    documentation: "",
    template,
    ...extra,
  }) as unknown as APIClassType;

describe("parseCatalogRows", () => {
  it("should_return_empty_list_when_flow_has_no_catalog_value", () => {
    expect(parseCatalogRows(undefined)).toEqual([]);
    expect(parseCatalogRows(null)).toEqual([]);
    expect(parseCatalogRows("not a list")).toEqual([]);
  });

  it("should_keep_a_valid_row_unchanged", () => {
    const row = {
      id: "r1",
      component_type: "URLComponent",
      display_name: "URL",
      label: "Docs fetcher",
      icon: "Globe",
      category: "data_source",
      status: false,
      searchable: false,
      settings: { timeout: 5, api_key: "OPENAI_API_KEY" },
      settings_load_from_db: ["api_key"],
      actions: [
        {
          name: "fetch",
          description: "Fetch a page",
          display_name: "Fetch",
          display_description: "Fetch a page",
          tags: ["fetch"],
          status: true,
        },
      ],
    };
    expect(parseCatalogRows([row])).toEqual([row]);
  });

  it("should_drop_rows_without_id_or_component_type_from_imported_flows", () => {
    const rows = parseCatalogRows([
      { component_type: "X" },
      { id: "a" },
      42,
      null,
      [],
      { id: "ok", component_type: "URLComponent" },
    ]);
    expect(rows.map((r) => r.id)).toEqual(["ok"]);
  });

  it("should_fill_defaults_when_optional_fields_are_missing_or_malformed", () => {
    const [row] = parseCatalogRows([
      {
        id: "r",
        component_type: "URLComponent",
        label: "   ",
        settings: ["bad"],
        settings_load_from_db: "api_key",
        actions: "bad",
      },
    ]);
    expect(row).toEqual({
      id: "r",
      component_type: "URLComponent",
      display_name: "URLComponent",
      label: "URLComponent",
      icon: "",
      category: "",
      status: false,
      settings: {},
      settings_load_from_db: [],
      actions: [],
      searchable: true,
    });
  });

  it("should_keep_only_string_names_in_settings_load_from_db", () => {
    const [row] = parseCatalogRows([
      {
        id: "r",
        component_type: "URLComponent",
        settings_load_from_db: ["api_key", 3, null, "token"],
      },
    ]);
    expect(row.settings_load_from_db).toEqual(["api_key", "token"]);
  });

  it("should_turn_a_row_on_only_when_status_is_true_as_the_run_does", () => {
    const rows = parseCatalogRows(
      [true, false, undefined, "true", 1, null].map((status, index) => ({
        id: `r${index}`,
        component_type: "URLComponent",
        status,
      })),
    );
    expect(rows.map((r) => r.status)).toEqual([
      true,
      false,
      false,
      false,
      false,
      false,
    ]);
  });

  it("should_make_a_row_unsearchable_only_when_searchable_is_false", () => {
    const rows = parseCatalogRows(
      [false, true, undefined, "false", 0, null].map((searchable, index) => ({
        id: `r${index}`,
        component_type: "URLComponent",
        searchable,
      })),
    );
    expect(rows.map((r) => r.searchable)).toEqual([
      false,
      true,
      true,
      true,
      true,
      true,
    ]);
  });
});

describe("parseActions", () => {
  it("should_drop_actions_without_name_or_tags", () => {
    const actions = parseActions([
      { name: "ok", tags: ["ok"], status: true, description: "" },
      { name: "no-tags" },
      { tags: ["no-name"] },
      "string",
    ]);
    expect(actions.map((a) => a.name)).toEqual(["ok"]);
  });

  it("should_fall_back_to_the_name_when_an_imported_action_has_no_display_name", () => {
    const [action] = parseActions([
      { name: "fetch_content", tags: ["fetch_content"], status: true },
    ]);
    expect(action).toEqual({
      name: "fetch_content",
      tags: ["fetch_content"],
      status: true,
      description: "",
      display_name: "fetch_content",
      display_description: "",
    });
  });

  it("should_replace_empty_or_non_string_text_fields", () => {
    const [action] = parseActions([
      {
        name: "fetch",
        tags: ["fetch"],
        status: false,
        display_name: "",
        description: 42,
        display_description: null,
        approval_actions: ["approve"],
      },
    ]);
    expect(action).toMatchObject({
      display_name: "fetch",
      description: "",
      display_description: "",
      approval_actions: ["approve"],
      status: false,
    });
  });

  it("should_keep_the_description_as_display_description_when_missing", () => {
    const [action] = parseActions([
      { name: "f", tags: ["f"], status: true, description: "Fetches" },
    ]);
    expect(action.display_description).toBe("Fetches");
  });
});

describe("isCatalogCandidate", () => {
  const toolCapable = component({ url: field({ tool_mode: true }) });

  it("should_accept_a_component_with_a_tool_mode_input", () => {
    expect(isCatalogCandidate("data_source", "URLComponent", toolCapable)).toBe(
      true,
    );
  });

  it("should_reject_custom_code_and_saved_components", () => {
    expect(
      isCatalogCandidate("custom_component", "CustomComponent", toolCapable),
    ).toBe(false);
    expect(isCatalogCandidate("saved_components", "MySaved", toolCapable)).toBe(
      false,
    );
  });

  it("should_reject_the_agent_itself", () => {
    expect(isCatalogCandidate("models_and_agents", "Agent", toolCapable)).toBe(
      false,
    );
  });

  it("should_reject_legacy_missing_and_non_tool_components", () => {
    expect(
      isCatalogCandidate(
        "data_source",
        "OldURL",
        component({ url: field({ tool_mode: true }) }, { legacy: true }),
      ),
    ).toBe(false);
    expect(isCatalogCandidate("data_source", "URLComponent", undefined)).toBe(
      false,
    );
    expect(
      isCatalogCandidate(
        "data_source",
        "URLComponent",
        component({ url: field() }),
      ),
    ).toBe(false);
  });
});

describe("isSettingsField", () => {
  it("should_accept_a_visible_non_tool_mode_input", () => {
    expect(isSettingsField("timeout", field({ type: "int" }))).toBe(true);
    expect(isSettingsField("api_key", field({ password: true }))).toBe(true);
  });

  it("should_reject_model_filled_handle_internal_and_hidden_inputs", () => {
    expect(isSettingsField("url", field({ tool_mode: true }))).toBe(false);
    expect(isSettingsField("llm", field({ type: "other" }))).toBe(false);
    expect(isSettingsField("code", field({ type: "code" }))).toBe(false);
    expect(isSettingsField("tools_metadata", field())).toBe(false);
    expect(isSettingsField("_type", field())).toBe(false);
    expect(isSettingsField("_frontend_node_id", field())).toBe(false);
    expect(isSettingsField("hidden", field({ show: false }))).toBe(false);
    expect(isSettingsField("ro", field({ readonly: true }))).toBe(false);
    expect(isSettingsField("missing", undefined)).toBe(false);
  });
});
