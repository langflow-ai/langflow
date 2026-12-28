import { useCallback, useMemo } from "react";
import type { handleOnNewValueType } from "@/CustomNodes/hooks/use-handle-new-value";
import { useTypesStore } from "@/stores/typesStore";
import type { APIClassType } from "@/types/api";
import { isSettingsField } from "../helpers/validation";
import type {
  CatalogRow,
  SettingsField,
  UpdateCatalogRow,
} from "../tool-catalog.types";

/**
 * The Settings form of a catalog row: the component's non-tool_mode inputs
 * with the row's saved values, required and basic fields before advanced ones.
 * A saved setting is a global variable only when `settings_load_from_db` lists it.
 */
export function useToolSettings(row: CatalogRow, updateRow: UpdateCatalogRow) {
  const component = useTypesStore(
    (state) => state.templates[row.component_type],
  ) as APIClassType | undefined;

  const { nodeClass, basicFields, advancedFields } = useMemo(() => {
    if (!component) {
      return { nodeClass: undefined, basicFields: [], advancedFields: [] };
    }
    const template = Object.fromEntries(
      Object.entries(component.template).map(([name, field]) => [
        name,
        name in row.settings
          ? {
              ...field,
              value: row.settings[name],
              load_from_db: row.settings_load_from_db.includes(name),
            }
          : field,
      ]),
    );
    const order = component.field_order ?? [];
    const rank = (name: string) =>
      order.includes(name) ? order.indexOf(name) : order.length;
    const fields = Object.entries(template)
      .filter(([name, field]) => isSettingsField(name, field))
      .map(([name, field]): SettingsField => ({ name, field }))
      .sort(
        (a, b) =>
          Number(Boolean(b.field.required)) -
            Number(Boolean(a.field.required)) || rank(a.name) - rank(b.name),
      );
    return {
      nodeClass: { ...component, template } as APIClassType,
      basicFields: fields.filter((f) => f.field.required || !f.field.advanced),
      advancedFields: fields.filter(
        (f) => !f.field.required && f.field.advanced,
      ),
    };
  }, [component, row.settings, row.settings_load_from_db]);

  const handleSettingChange = useCallback(
    (name: string): handleOnNewValueType =>
      (changes) => {
        const hasValue = "value" in changes;
        const hasMode = "load_from_db" in changes;
        if (!hasValue && !hasMode) return;
        const isSameValue =
          !hasValue ||
          (name in row.settings && row.settings[name] === changes.value);
        const isSameMode =
          !hasMode ||
          row.settings_load_from_db.includes(name) ===
            Boolean(changes.load_from_db);
        if (isSameValue && isSameMode) return;
        updateRow(row.id, (latest) => {
          const listed = latest.settings_load_from_db.filter((n) => n !== name);
          const isVariable = hasMode
            ? Boolean(changes.load_from_db)
            : latest.settings_load_from_db.includes(name);
          return {
            settings: hasValue
              ? { ...latest.settings, [name]: changes.value }
              : latest.settings,
            settings_load_from_db: isVariable ? [...listed, name] : listed,
          };
        });
      },
    [row.id, row.settings, row.settings_load_from_db, updateRow],
  );

  return {
    nodeClass,
    basicFields,
    advancedFields,
    handleSettingChange,
  };
}
