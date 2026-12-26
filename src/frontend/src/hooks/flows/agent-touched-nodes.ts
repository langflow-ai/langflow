type CanvasNode = {
  id: string;
  data?: { node?: { template?: Record<string, unknown> } };
};
type CanvasEdge = { id: string; source: string; target: string };
type Canvas = { nodes: CanvasNode[]; edges: CanvasEdge[] };

const fieldValues = (node: CanvasNode): string => {
  const template = node.data?.node?.template ?? {};
  const values = Object.keys(template)
    .sort()
    .map((name) => {
      const field = template[name];
      return [
        name,
        field && typeof field === "object" && "value" in field
          ? field.value
          : field,
      ];
    });
  return JSON.stringify(values);
};

/**
 * The components an outside agent changed between two states of the canvas:
 * added ones, ones with a field value that changed, and both ends of each new
 * connection. A move alone does not count.
 */
export function agentTouchedNodeIds(before: Canvas, after: Canvas): string[] {
  const previous = new Map(
    before.nodes.map((node) => [node.id, fieldValues(node)]),
  );
  const touched = new Set<string>();
  for (const node of after.nodes) {
    const was = previous.get(node.id);
    if (was === undefined || was !== fieldValues(node)) touched.add(node.id);
  }
  const previousEdges = new Set(before.edges.map((edge) => edge.id));
  const present = new Set(after.nodes.map((node) => node.id));
  for (const edge of after.edges) {
    if (previousEdges.has(edge.id)) continue;
    for (const end of [edge.source, edge.target]) {
      if (present.has(end)) touched.add(end);
    }
  }
  return [...touched];
}
