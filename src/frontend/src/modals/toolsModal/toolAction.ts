import type { ToolAction } from "@/types/components";

export function actionName(row: ToolAction) {
  return row.name ?? row.tags?.[0] ?? "unnamed";
}

export function actionId(row: ToolAction) {
  return row.id ?? row.tags?.[0] ?? row.name;
}
