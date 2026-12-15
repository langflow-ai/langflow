import type { APIClassType } from "@/types/api";
import { isRecord } from "./parsing";

// The variable picker marks API key references with load_from_db, as on nodes.
const isKeptReference = (name: string, loadFromDb: unknown[]): boolean =>
  name === "api_key" && loadFromDb.includes(name);

/**
 * Whether a saved setting may hold a secret. Without the component's template
 * (type not installed) every string setting counts, so export fails closed.
 */
const isSecretSetting = (
  name: string,
  value: unknown,
  component: APIClassType | undefined,
): boolean =>
  component
    ? component.template?.[name]?.password === true
    : typeof value === "string";

/**
 * Clears literal secrets from saved `tool_catalog` rows, applying the node rule
 * of `removeApiKeys` per row: password settings are emptied and dropped from
 * `settings_load_from_db`, except an `api_key` that names a global variable.
 */
export function removeCatalogSecrets(
  rows: unknown[],
  templates: Record<string, APIClassType>,
): unknown[] {
  return rows.map((row) => {
    if (!isRecord(row) || !isRecord(row.settings)) return row;
    const type = row.component_type;
    const component =
      typeof type === "string" && Object.hasOwn(templates, type)
        ? templates[type]
        : undefined;
    const loadFromDb = Array.isArray(row.settings_load_from_db)
      ? row.settings_load_from_db
      : [];
    const cleared = Object.entries(row.settings)
      .filter(
        ([name, value]) =>
          isSecretSetting(name, value, component) &&
          !isKeptReference(name, loadFromDb),
      )
      .map(([name]) => name);
    if (cleared.length === 0) return row;
    return {
      ...row,
      settings: {
        ...row.settings,
        ...Object.fromEntries(cleared.map((name) => [name, ""])),
      },
      settings_load_from_db: loadFromDb.filter(
        (name) => typeof name !== "string" || !cleared.includes(name),
      ),
    };
  });
}
