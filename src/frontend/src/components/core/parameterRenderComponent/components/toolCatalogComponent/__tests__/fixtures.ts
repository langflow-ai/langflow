import type { APIClassType, InputFieldType } from "@/types/api";
import type { CatalogRow, ToolActionRow } from "../tool-catalog.types";

// Same fields the backend writes for each tools_metadata row.
export const action = (tag: string, status = true): ToolActionRow => ({
  name: tag,
  description: `${tag} description`,
  display_name: tag,
  display_description: `${tag} description`,
  tags: [tag],
  status,
});

export const row = (overrides: Partial<CatalogRow> = {}): CatalogRow => ({
  id: "row-1",
  component_type: "URLComponent",
  display_name: "URL",
  label: "URL",
  icon: "Globe",
  category: "data_source",
  status: true,
  settings: {},
  settings_load_from_db: [],
  actions: [action("fetch_content"), action("fetch_text")],
  ...overrides,
});

export const inputField = (
  overrides: Partial<InputFieldType> = {},
): InputFieldType => ({
  type: "str",
  required: false,
  list: false,
  show: true,
  readonly: false,
  ...overrides,
});

export const component = (
  displayName: string,
  template: Record<string, InputFieldType | object>,
  extra: Partial<APIClassType> = {},
): APIClassType =>
  ({
    display_name: displayName,
    description: `${displayName} does things`,
    documentation: "",
    icon: displayName,
    template: { code: { value: `class ${displayName}: pass` }, ...template },
    ...extra,
  }) as APIClassType;

export const toolComponent = (displayName: string, extra = {}) =>
  component(
    displayName,
    { url: inputField({ tool_mode: true }) },
    extra as Partial<APIClassType>,
  );
