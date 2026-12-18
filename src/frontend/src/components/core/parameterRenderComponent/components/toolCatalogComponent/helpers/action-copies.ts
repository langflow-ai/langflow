import type {
  CatalogRow,
  ToolActionRow,
  ToolCopy,
} from "../tool-catalog.types";

/** Actions are matched across copies by their first tag, as the run does. */
export const getActionKey = (action: ToolActionRow): string =>
  action.tags[0] ?? action.name;

export const hasActionOn = (copy: ToolCopy, tag: string): boolean =>
  copy.actions.some((action) => getActionKey(action) === tag && action.status);

export const getActionsSwitchedOff = (
  actions: ToolActionRow[],
  tag: string,
): ToolActionRow[] =>
  actions.map((action) =>
    getActionKey(action) === tag ? { ...action, status: false } : action,
  );

/** A catalog row as a copy; a row switched off as a whole has no action on. */
export const getCatalogCopy = (
  row: CatalogRow,
  ownerNodeId?: string,
): ToolCopy => ({
  kind: "catalog",
  id: row.id,
  label: row.label,
  componentType: row.component_type,
  actions: row.status ? row.actions : [],
  ownerNodeId,
});
