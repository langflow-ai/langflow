import type { Location } from "react-router-dom";

/** The query parameter that pins a run in the canvas run inspector. */
export const RUN_SEARCH_PARAM = "run";

/**
 * The flow page with `runId` pinned in the canvas run inspector. Opening it
 * shows the inspection panel on the **Run data** tab.
 */
export function flowRunPath(flowId: string, runId: string): string {
  const search = new URLSearchParams({ [RUN_SEARCH_PARAM]: runId });
  return `/flow/${encodeURIComponent(flowId)}?${search.toString()}`;
}

/** `search` with `runId` pinned, keeping every other query parameter. */
export function searchWithPinnedRun(search: string, runId: string): string {
  const params = new URLSearchParams(search);
  params.set(RUN_SEARCH_PARAM, runId);
  return `?${params.toString()}`;
}

type LocationParts = Pick<Location, "pathname" | "search" | "hash">;

function searchWithoutRun(search: string): string {
  const params = new URLSearchParams(search);
  params.delete(RUN_SEARCH_PARAM);
  params.sort();
  return params.toString();
}

/**
 * True when going from `current` to `next` changes the pinned run and nothing
 * else: the path, the hash, and every other query parameter stay the same.
 *
 * Pinning a run neither leaves the flow nor edits it, so the flow page's
 * unsaved-changes guard lets these navigations through. Otherwise picking a
 * run would ask to save the flow, or stop a build that is running.
 */
export function changesOnlyPinnedRun(
  current: LocationParts,
  next: LocationParts,
): boolean {
  if (current.pathname !== next.pathname || current.hash !== next.hash) {
    return false;
  }
  const currentRun = new URLSearchParams(current.search).get(RUN_SEARCH_PARAM);
  const nextRun = new URLSearchParams(next.search).get(RUN_SEARCH_PARAM);
  return (
    currentRun !== nextRun &&
    searchWithoutRun(current.search) === searchWithoutRun(next.search)
  );
}
