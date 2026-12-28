import { useCallback, useMemo, useRef } from "react";
import type { handleOnNewValueType } from "@/CustomNodes/hooks/use-handle-new-value";
import { useTypesStore } from "@/stores/typesStore";
import { parseCatalogRows } from "../helpers/parsing";
import type { CatalogRow, CatalogRowPatch } from "../tool-catalog.types";

/**
 * The Agent's saved catalog rows, which of them name a component this server
 * lacks, and the edits that write them back to the field.
 */
export function useCatalogRows(
  value: unknown,
  handleOnNewValue: handleOnNewValueType,
) {
  const rows = useMemo(() => parseCatalogRows(value), [value]);
  const templates = useTypesStore((state) => state.templates);

  // Two edits can land in one tick (closing the detail saves the label and the
  // actions); each must build on the other, not on the last render's rows.
  const latestRows = useRef(rows);
  latestRows.current = rows;

  const write = useCallback(
    (update: (current: CatalogRow[]) => CatalogRow[]) => {
      const next = update(latestRows.current);
      latestRows.current = next;
      handleOnNewValue({ value: next });
    },
    [handleOnNewValue],
  );

  // Until the palette loads every type looks missing; report none until then.
  const unavailableIds = useMemo(
    () =>
      Object.keys(templates).length === 0
        ? new Set<string>()
        : new Set(
            rows
              .filter((row) => !templates[row.component_type])
              .map((row) => row.id),
          ),
    [rows, templates],
  );

  const addRow = useCallback(
    (row: CatalogRow) => write((current) => [...current, row]),
    [write],
  );

  const updateRow = useCallback(
    (id: string, patch: CatalogRowPatch) =>
      write((current) =>
        current.map((row) =>
          row.id === id
            ? { ...row, ...(typeof patch === "function" ? patch(row) : patch) }
            : row,
        ),
      ),
    [write],
  );

  const removeRow = useCallback(
    (id: string) => write((current) => current.filter((row) => row.id !== id)),
    [write],
  );

  return { rows, unavailableIds, addRow, updateRow, removeRow };
}
