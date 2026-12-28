import { isHandleInput } from "@/CustomNodes/helpers/parameter-filtering";
import type { APIClassType, InputFieldType } from "@/types/api";
import { checkHasToolMode } from "@/utils/reactflowUtils";
import {
  EXCLUDED_CATEGORIES,
  EXCLUDED_COMPONENT_TYPES,
  NON_SETTING_FIELDS,
} from "../tool-catalog.constants";

/** Whether a palette component can be offered in the tool catalog. */
export function isCatalogCandidate(
  category: string,
  componentType: string,
  component: APIClassType | undefined,
): boolean {
  if (!component || EXCLUDED_CATEGORIES.has(category)) return false;
  if (EXCLUDED_COMPONENT_TYPES.has(componentType)) return false;
  if (component.legacy) return false;
  return checkHasToolMode(component.template);
}

/**
 * Whether a template input belongs in a catalog row's Settings form. Model-filled
 * (tool_mode) inputs, connection-only handles and internals never do.
 */
export function isSettingsField(
  name: string,
  field: InputFieldType | undefined,
): boolean {
  if (!field || name.startsWith("_") || NON_SETTING_FIELDS.has(name)) {
    return false;
  }
  if (!field.show || field.readonly || field.tool_mode) return false;
  return !isHandleInput(field);
}
