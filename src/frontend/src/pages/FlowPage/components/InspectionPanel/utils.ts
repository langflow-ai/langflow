import type { InputFieldType } from "@/types/api";

const MAX_DEFAULT_LENGTH = 40;

/**
 * Humanizes a template field default value for the parameter manager rows.
 * Booleans map to Enabled/Disabled, empty values to Empty/None, and long
 * strings are truncated. The returned token for empty/boolean cases is an
 * i18n key suffix resolved by the caller.
 */
export function getDefaultDisplay(
  field: InputFieldType | undefined,
  factoryValue?: unknown,
): { token: "enabled" | "disabled" | "empty" | "none" } | { text: string } {
  const value = factoryValue !== undefined ? factoryValue : field?.value;

  if (field?.type === "bool") {
    return { token: value ? "enabled" : "disabled" };
  }
  if (value === undefined || value === null || value === "") {
    return { token: "empty" };
  }
  if (
    field?.type === "slider" &&
    field.value_inverted &&
    Number.isFinite(Number(value))
  ) {
    const range = field.rangeSpec ?? field.range_spec;
    const min = range?.min ?? -2;
    const max = range?.max ?? 2;
    const clamped = Math.min(max, Math.max(min, Number(value)));
    return { text: (min + max - clamped).toFixed(2) };
  }
  if (Array.isArray(value)) {
    // The Agent's Tool Catalog sits beside the Tools handle, which says Empty.
    return value.length === 0
      ? { token: field?.type === "tool_catalog" ? "empty" : "none" }
      : { text: truncate(value.join(", ")) };
  }
  if (typeof value === "object") {
    const keys = Object.keys(value as Record<string, unknown>);
    return keys.length === 0
      ? { token: "none" }
      : { text: truncate(JSON.stringify(value)) };
  }
  return { text: truncate(String(value)) };
}

function truncate(text: string): string {
  return text.length > MAX_DEFAULT_LENGTH
    ? `${text.slice(0, MAX_DEFAULT_LENGTH)}…`
    : text;
}

/**
 * Whether the field currently holds no usable value. Hiding a required field
 * in this state would make the flow fail validation with the culprit no
 * longer visible on the node, so the panel blocks removing it (LE-1810).
 * Booleans are never empty — false is a valid value.
 */
export function isValueEmpty(field: InputFieldType | undefined): boolean {
  const value = field?.value;
  if (field?.type === "bool") return false;
  if (value === undefined || value === null || value === "") return true;
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === "object") {
    return Object.keys(value as Record<string, unknown>).length === 0;
  }
  return false;
}
