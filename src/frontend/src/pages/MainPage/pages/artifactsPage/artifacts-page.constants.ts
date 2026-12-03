import { PLAYGROUND_ARTIFACT_KIND_ICONS } from "@/components/core/chatComponents/artifact/playground-artifact.constants";
import type { PlaygroundArtifactKind } from "@/types/chat";

/** Rows per page. The route caps `limit` at 100. */
export const ARTIFACTS_PAGE_SIZE = 20;

/** Same 300ms the flow sidebar and the chunk search use. */
export const ARTIFACTS_SEARCH_DEBOUNCE_MS = 300;

/** Query-string keys, so search, type and page survive a reload and a share. */
export const ARTIFACTS_PARAM = {
  search: "search",
  kind: "kind",
  page: "page",
} as const;

/** Value of the type filter that sends no `kind` to the server. */
export const ARTIFACT_KIND_ALL = "all";

/** The kinds the server accepts, taken from the icon map so there is one list. */
export const ARTIFACT_KINDS = Object.keys(
  PLAYGROUND_ARTIFACT_KIND_ICONS,
) as PlaygroundArtifactKind[];
