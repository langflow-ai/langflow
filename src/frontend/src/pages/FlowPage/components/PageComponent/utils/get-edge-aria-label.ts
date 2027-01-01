import type { AllNodeType, EdgeType } from "@/types/flow";
import { formatFieldPath, getEdgeFieldMapping } from "@/utils/field-mapping";

/**
 * ReactFlow's EdgeWrapper reads `edge.ariaLabel` natively and uses it to name
 * the wrapping <g> (a widget role — we set ariaRole="button" — when focusable,
 * role="img", a pruned leaf, otherwise). Setting it here, at build time, is the single source of truth:
 * it replaces RF's raw-id default instead of layering a second, redundant
 * name on the interaction path inside DefaultEdge.
 */
export function getEdgeAriaLabel(
  edge: EdgeType,
  getNode: (id: string) => AllNodeType | undefined,
  t: (key: string, options?: Record<string, unknown>) => string,
): string {
  const sourceNode = getNode(edge.source);
  const targetNode = getNode(edge.target);
  const source = sourceNode?.data?.node?.display_name ?? edge.source;
  const target = targetNode?.data?.node?.display_name ?? edge.target;
  // A mapped edge passes one field, so its name says which.
  const mapping = getEdgeFieldMapping(edge);
  if (mapping) {
    return t("edge.ariaLabelMapped", {
      source,
      target,
      path: formatFieldPath(mapping.path),
    });
  }
  return t("edge.ariaLabel", { source, target });
}
