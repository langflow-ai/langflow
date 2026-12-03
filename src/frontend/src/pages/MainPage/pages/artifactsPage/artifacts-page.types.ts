import type { PlaygroundArtifactInfo } from "@/components/core/chatComponents/artifact/playground-artifact.types";

/**
 * What the Flow column can say about one artifact.
 *
 * `deleted` and `unresolved` are both ordinary states: the FK is
 * `ondelete="SET NULL"` so a deleted flow leaves `flow_id: null`, and SQLite
 * only applies that action with `PRAGMA foreign_keys=ON`, so an id that no
 * flow answers to is equally expected. Neither may render as a blank cell or
 * a link that goes nowhere.
 */
export type ArtifactFlowCell =
  | { state: "pending" }
  | { state: "deleted" }
  | { state: "unresolved"; flowId: string }
  | { state: "resolved"; flowId: string; name: string };

/** One gallery row: the artifact as listed, plus its resolved flow cell. */
export interface ArtifactRow {
  artifact: PlaygroundArtifactInfo;
  flow: ArtifactFlowCell;
}
