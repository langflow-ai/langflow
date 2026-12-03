import type { PlaygroundArtifactKind } from "@/types/chat";

/** One entry of an artifact's version list (`ArtifactVersionInfo`). */
export interface PlaygroundArtifactVersionSummary {
  version: number;
  size_bytes: number;
  session_id?: string | null;
  created_at: string;
}

/**
 * `ArtifactInfo` — one artifact as the gallery and the chat reference see it.
 * Carries no content: the gallery lists these and fetches a version's body
 * only when the viewer opens.
 */
export interface PlaygroundArtifactInfo {
  id: string;
  key: string;
  title: string;
  kind: PlaygroundArtifactKind;
  language?: string | null;
  /**
   * `null` once the producing flow is deleted (the FK is `ondelete="SET NULL"`),
   * and possibly an id no flow answers to: SQLite only enforces the FK action
   * with `PRAGMA foreign_keys=ON`. Artifacts outlive their flows by design, so
   * both are ordinary rows rather than errors.
   */
  flow_id?: string | null;
  latest_version: number;
  created_at: string;
  updated_at: string;
}

/**
 * `GET /api/v1/artifacts/{id}` — `ArtifactDetail`: metadata plus the complete
 * version list, newest first. The list is not paginated: an artifact has tens
 * of versions, so the stepper gets its total from `versions.length` rather
 * than from a second request.
 */
export interface PlaygroundArtifactMetadata extends PlaygroundArtifactInfo {
  versions: PlaygroundArtifactVersionSummary[];
}

/** `GET /api/v1/artifacts` — `ArtifactListResponse`: one page, newest first. */
export interface PlaygroundArtifactList {
  artifacts: PlaygroundArtifactInfo[];
  total: number;
  page: number;
  limit: number;
  total_pages: number;
}

/** `GET /api/v1/artifacts/{id}/versions/{n}` — `ArtifactVersionContent`. */
export interface PlaygroundArtifactVersion {
  artifact_id: string;
  version: number;
  kind: PlaygroundArtifactKind;
  language?: string | null;
  title: string;
  content: string;
  size_bytes: number;
  session_id?: string | null;
  created_at: string;
}
