import type { AllNodeType } from "@/types/flow";
import { nodeWithGroupValues, walkFlowNodes } from "@/utils/grouped-nodes";

// Python truthiness, as the backend's `any(action.get("approval_actions"))`.
const isTruthyInPython = (value: unknown): boolean => {
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object" && value !== null)
    return Object.keys(value).length > 0;
  return Boolean(value);
};

const hasApprovalRow = (rows: unknown): boolean =>
  Array.isArray(rows) &&
  rows.some((row) => isTruthyInPython(row?.approval_actions));

/**
 * Whether a node gates any tool action on approval: a Tool Mode
 * `tools_metadata` row or an Agent `tool_catalog` action. Row and action
 * status are ignored, so a switched-off tool still counts (fail closed).
 * Mirrors the backend's `template_requests_approval` (lfx/run/hitl.py).
 */
export function templateRequestsApproval(template: unknown): boolean {
  if (typeof template !== "object" || template === null) return false;
  const fields = template as Record<string, { value?: unknown } | undefined>;
  if (hasApprovalRow(fields.tools_metadata?.value)) return true;
  const catalog = fields.tool_catalog?.value;
  return (
    Array.isArray(catalog) &&
    catalog.some((row) => hasApprovalRow(row?.actions))
  );
}

/**
 * Whether a run of these nodes can pause: any node, at any group depth, is a
 * Human Input or gates a tool action on approval. Each node is judged with its
 * group's values, which win at run time. Mirrors the backend's
 * `_pauses_anywhere` (langflow/api/v1/run_validation.py).
 */
export function nodesCanSuspend(nodes: AllNodeType[]): boolean {
  if (!Array.isArray(nodes)) return false;
  for (const context of walkFlowNodes(nodes)) {
    const { data } = nodeWithGroupValues(context);
    if (
      data?.type === "HumanInput" ||
      templateRequestsApproval(data?.node?.template)
    )
      return true;
  }
  return false;
}
