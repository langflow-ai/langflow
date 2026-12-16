import type { APIClassType } from "@/types/api";
import { TOOL_CATALOG_FIELD } from "../tool-catalog.constants";
import { isRecord } from "./parsing";

// The variable picker marks API key references with load_from_db, as on nodes.
const isKeptReference = (name: string, loadFromDb: unknown[]): boolean =>
  name === "api_key" && loadFromDb.includes(name);

/**
 * Whether a saved setting may hold a secret. Without the component's template
 * (type not installed) every string, object or array setting counts, so export
 * fails closed.
 */
const isSecretSetting = (
  name: string,
  value: unknown,
  component: APIClassType | undefined,
): boolean =>
  component
    ? component.template?.[name]?.password === true
    : typeof value === "string" ||
      (typeof value === "object" && value !== null);

const emptyValueLike = (value: unknown): unknown => {
  if (Array.isArray(value)) return [];
  return isRecord(value) ? {} : "";
};

function removeRowSecrets(
  row: unknown,
  templates: Record<string, APIClassType>,
  openCatalogs: Set<unknown[]>,
): unknown {
  if (!isRecord(row) || !isRecord(row.settings)) return row;
  const type = row.component_type;
  const component =
    typeof type === "string" && Object.hasOwn(templates, type)
      ? templates[type]
      : undefined;
  const loadFromDb = Array.isArray(row.settings_load_from_db)
    ? row.settings_load_from_db
    : [];
  const settings = { ...row.settings };
  const cleared: string[] = [];
  for (const [name, value] of Object.entries(row.settings)) {
    // An Agent row carries its own catalog; anything but a row list is cleared.
    if (name === TOOL_CATALOG_FIELD && value != null) {
      settings[name] = Array.isArray(value)
        ? removeCatalogRowSecrets(value, templates, openCatalogs)
        : emptyValueLike(value);
    } else if (
      isSecretSetting(name, value, component) &&
      !isKeptReference(name, loadFromDb)
    ) {
      settings[name] = emptyValueLike(value);
      cleared.push(name);
    }
  }
  if (cleared.length === 0) return { ...row, settings };
  return {
    ...row,
    settings,
    settings_load_from_db: loadFromDb.filter(
      (name) => typeof name !== "string" || !cleared.includes(name),
    ),
  };
}

function removeCatalogRowSecrets(
  rows: unknown[],
  templates: Record<string, APIClassType>,
  openCatalogs: Set<unknown[]>,
): unknown[] {
  // A catalog that contains itself would recurse forever; drop the cycle.
  if (openCatalogs.has(rows)) return [];
  openCatalogs.add(rows);
  const cleaned = rows.map((row) =>
    removeRowSecrets(row, templates, openCatalogs),
  );
  openCatalogs.delete(rows);
  return cleaned;
}

/**
 * Clears literal secrets from saved `tool_catalog` rows, applying the node rule
 * of `removeApiKeys` per row: password settings are emptied and dropped from
 * `settings_load_from_db`, except an `api_key` that names a global variable.
 * An Agent row's own `tool_catalog` setting is cleaned the same way, at any depth.
 */
export function removeCatalogSecrets(
  rows: unknown[],
  templates: Record<string, APIClassType>,
): unknown[] {
  return removeCatalogRowSecrets(rows, templates, new Set());
}
