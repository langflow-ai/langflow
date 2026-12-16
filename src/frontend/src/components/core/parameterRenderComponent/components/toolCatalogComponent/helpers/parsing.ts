import type { CatalogRow, ToolActionRow } from "../tool-catalog.types";

export const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const stringOr = (value: unknown, fallback: string): string =>
  typeof value === "string" && value !== "" ? value : fallback;

/**
 * Reads saved actions, dropping entries without a name or tags. An imported
 * flow may omit the text fields the Actions table reads, so they fall back
 * to the action's name.
 */
export function parseActions(value: unknown): ToolActionRow[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter(
      (action): action is Record<string, unknown> & ToolActionRow =>
        isRecord(action) &&
        typeof action.name === "string" &&
        Array.isArray(action.tags),
    )
    .map((action) => {
      const description = stringOr(action.description, "");
      return {
        ...action,
        description,
        display_name: stringOr(action.display_name, action.name),
        display_description: stringOr(action.display_description, description),
      };
    });
}

/**
 * Reads the saved `tool_catalog` value. Old flows have none, and an imported
 * flow may carry anything, so rows without an id or component type are dropped.
 */
export function parseCatalogRows(value: unknown): CatalogRow[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isRecord).flatMap((row) => {
    if (typeof row.id !== "string" || typeof row.component_type !== "string") {
      return [];
    }
    const displayName =
      typeof row.display_name === "string"
        ? row.display_name
        : row.component_type;
    return [
      {
        id: row.id,
        component_type: row.component_type,
        display_name: displayName,
        label:
          typeof row.label === "string" && row.label.trim() !== ""
            ? row.label
            : displayName,
        icon: typeof row.icon === "string" ? row.icon : "",
        category: typeof row.category === "string" ? row.category : "",
        status: row.status === true,
        settings: isRecord(row.settings) ? row.settings : {},
        settings_load_from_db: Array.isArray(row.settings_load_from_db)
          ? row.settings_load_from_db.filter(
              (name): name is string => typeof name === "string",
            )
          : [],
        actions: parseActions(row.actions),
        searchable: row.searchable !== false,
      },
    ];
  });
}
