import type { APIClassType, InputFieldType } from "@/types/api";

/** One action of a tool, same shape as `template.tools_metadata.value` rows. */
export type ToolActionRow = {
  name: string;
  description: string;
  tags: string[];
  status: boolean;
  display_name?: string;
  display_description?: string;
  readonly?: boolean;
  args?: Record<string, unknown>;
  approval_actions?: string[];
};

/** A tool attached to the Agent from the catalog (the `tool_catalog` field contract). */
export type CatalogRow = {
  id: string;
  component_type: string;
  display_name: string;
  label: string;
  icon: string;
  category: string;
  status: boolean;
  settings: Record<string, unknown>;
  /** Settings whose value is a global-variable name; any other setting is used literally. */
  settings_load_from_db: string[];
  actions: ToolActionRow[];
  /** Above the Agent's tool search threshold, a searchable tool loads only once the model searches for it. Missing means true. */
  searchable?: boolean;
};

type CatalogRowFields = Partial<Omit<CatalogRow, "id">>;

/** Fields to change on a row, or a function of the row's latest saved state. */
export type CatalogRowPatch =
  | CatalogRowFields
  | ((row: CatalogRow) => CatalogRowFields);

export type UpdateCatalogRow = (id: string, patch: CatalogRowPatch) => void;

export type CatalogOption = {
  componentType: string;
  category: string;
  component: APIClassType;
  isWired: boolean;
};

export type CatalogOptionGroup = {
  category: string;
  label: string;
  options: CatalogOption[];
};

/** Any tool on an Agent: a catalog row or a component wired into the Tools handle. */
export type ToolCopy = {
  kind: "catalog" | "wired";
  id: string;
  label: string;
  componentType: string;
  actions: ToolActionRow[];
  /** For a catalog row seen from a wired node: the Agent node holding the row. */
  ownerNodeId?: string;
};

/** An action switched off in one copy (catalog row or wired node) that is still on in another copy. */
export type ActionCopyNote = {
  sourceId: string;
  tag: string;
  actionName: string;
  copy: ToolCopy;
};

/** One input of a catalog row's Settings form, with the row's saved value. */
export type SettingsField = { name: string; field: InputFieldType };
