import type { ArtifactFlowCell } from "../artifacts-page.types";

/**
 * Which Flow cell an artifact gets. Pure, because the three outcomes are the
 * part of this page most worth testing on its own.
 *
 * An id we cannot resolve stays `unresolved` rather than falling back to
 * `deleted`: the flow may exist and simply not be in the list we hold (scoped
 * to a project, or still loading), so claiming it was deleted would be a
 * statement we cannot make. While the flow list is still loading, an artifact
 * that names a flow is `pending` — the cell waits instead of guessing.
 */
export const resolveArtifactFlow = (
  flowId: string | null | undefined,
  flowNames: ReadonlyMap<string, string>,
  isFlowsLoading: boolean,
): ArtifactFlowCell => {
  if (!flowId) return { state: "deleted" };
  const name = flowNames.get(flowId);
  if (name !== undefined && name !== "")
    return { state: "resolved", flowId, name };
  if (isFlowsLoading) return { state: "pending" };
  return { state: "unresolved", flowId };
};
