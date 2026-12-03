import { useEffect, useMemo } from "react";
import { useGetPlaygroundArtifacts } from "@/controllers/API/queries/artifacts";
import {
  ARTIFACT_KIND_ALL,
  ARTIFACTS_PAGE_SIZE,
} from "../artifacts-page.constants";
import type { ArtifactRow } from "../artifacts-page.types";
import { resolveArtifactFlow } from "../helpers/resolve-artifact-flow";
import { useArtifactFlowNames } from "./use-artifact-flow-names";
import {
  type ArtifactsUrlState,
  useArtifactsUrlState,
} from "./use-artifacts-url-state";

export interface ArtifactsGallery {
  filters: ArtifactsUrlState;
  rows: ArtifactRow[];
  total: number;
  totalPages: number;
  pageSize: number;
  isLoading: boolean;
  isError: boolean;
  /** True only when the account has no artifacts at all, not when a filter hides them. */
  isEmpty: boolean;
  hasFilters: boolean;
}

/**
 * The gallery's data: one page of artifacts for the current URL state, each
 * row joined to the flow that produced it. Paging is server-side, so the hook
 * turns a 1-based page into the route's `offset`.
 *
 * A page past the end is corrected to the last real page rather than rendered
 * as an empty result. It is reachable by a shared or edited link, and without
 * being reachable that way at all: sitting on the last page while rows go away
 * (a delete, a new filter) leaves the page number pointing past the end. Left
 * alone it shows an empty table, and — with one page of results — no pager to
 * get back with, so the only way out is editing the URL.
 */
export const useArtifactsGallery = (): ArtifactsGallery => {
  const filters = useArtifactsUrlState();
  const { flowNames, isLoading: isFlowsLoading } = useArtifactFlowNames();

  const { data, isLoading, isError } = useGetPlaygroundArtifacts({
    limit: ARTIFACTS_PAGE_SIZE,
    offset: (filters.page - 1) * ARTIFACTS_PAGE_SIZE,
    search: filters.search || undefined,
    kind: filters.kind === ARTIFACT_KIND_ALL ? undefined : filters.kind,
  });

  const total = data?.total ?? 0;
  const totalPages = data?.total_pages ?? 0;
  // Only once a response is in hand: before that, any page could be valid.
  const isPageOutOfRange =
    data !== undefined && total > 0 && filters.page > totalPages;
  const setPage = filters.setPage;

  useEffect(() => {
    if (!isPageOutOfRange) return;
    setPage(totalPages, true);
  }, [isPageOutOfRange, totalPages, setPage]);

  const rows = useMemo(
    () =>
      (data?.artifacts ?? []).map((artifact) => ({
        artifact,
        flow: resolveArtifactFlow(artifact.flow_id, flowNames, isFlowsLoading),
      })),
    [data, flowNames, isFlowsLoading],
  );

  const hasFilters =
    filters.search !== "" || filters.kind !== ARTIFACT_KIND_ALL;

  return {
    filters,
    rows,
    total,
    totalPages,
    pageSize: ARTIFACTS_PAGE_SIZE,
    // The correction lands on the next render, so the body waits rather than
    // flashing an empty state for a page that is about to be replaced.
    isLoading: isLoading || isPageOutOfRange,
    isError,
    // Read off `total`, not off this page's rows: a page with nothing on it is
    // not an account with nothing in it.
    isEmpty: !isLoading && !isError && total === 0 && !hasFilters,
    hasFilters,
  };
};
