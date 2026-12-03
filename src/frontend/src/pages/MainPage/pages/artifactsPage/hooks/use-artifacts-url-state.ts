import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import type { PlaygroundArtifactKind } from "@/types/chat";
import {
  ARTIFACT_KIND_ALL,
  ARTIFACT_KINDS,
  ARTIFACTS_PARAM,
  ARTIFACTS_SEARCH_DEBOUNCE_MS,
} from "../artifacts-page.constants";

export interface ArtifactsUrlState {
  /** What the search box shows: updates on every keystroke. */
  searchInput: string;
  /** What the request uses: settles 300ms after typing stops. */
  search: string;
  kind: PlaygroundArtifactKind | typeof ARTIFACT_KIND_ALL;
  page: number;
  setSearch: (value: string) => void;
  setKind: (value: string) => void;
  setPage: (page: number, replace?: boolean) => void;
}

const parsePage = (raw: string | null): number => {
  const page = Number(raw);
  return Number.isInteger(page) && page >= 1 ? page : 1;
};

const parseKind = (
  raw: string | null,
): PlaygroundArtifactKind | typeof ARTIFACT_KIND_ALL =>
  ARTIFACT_KINDS.includes(raw as PlaygroundArtifactKind)
    ? (raw as PlaygroundArtifactKind)
    : ARTIFACT_KIND_ALL;

/**
 * Search, type filter and page live in the query string, so a filtered gallery
 * is shareable and the back button steps through it. The URL is the single
 * source of truth; the only local state is the search box's own text, which
 * runs ahead of the debounced URL value while someone types.
 *
 * A new search or filter resets to page 1: page 7 of a different result set is
 * a page that may not exist.
 */
export const useArtifactsUrlState = (): ArtifactsUrlState => {
  const [searchParams, setSearchParams] = useSearchParams();
  const urlSearch = searchParams.get(ARTIFACTS_PARAM.search) ?? "";
  const [searchInput, setSearchInput] = useState(urlSearch);

  // Back/forward and a shared link change the URL under us; follow it.
  useEffect(() => {
    setSearchInput(urlSearch);
  }, [urlSearch]);

  const writeParams = useCallback(
    (changes: Record<string, string | null>, replace: boolean) => {
      setSearchParams(
        (current) => {
          const next = new URLSearchParams(current);
          for (const [key, value] of Object.entries(changes)) {
            if (value === null || value === "") next.delete(key);
            else next.set(key, value);
          }
          return next;
        },
        { replace },
      );
    },
    [setSearchParams],
  );

  useEffect(() => {
    if (searchInput === urlSearch) return;
    const timer = setTimeout(() => {
      // Replace: typing must not leave one history entry per debounce.
      writeParams(
        {
          [ARTIFACTS_PARAM.search]: searchInput,
          [ARTIFACTS_PARAM.page]: null,
        },
        true,
      );
    }, ARTIFACTS_SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [searchInput, urlSearch, writeParams]);

  const setKind = useCallback(
    (value: string) => {
      // Push: a filter change is a step the back button should undo.
      writeParams(
        {
          [ARTIFACTS_PARAM.kind]: value === ARTIFACT_KIND_ALL ? null : value,
          [ARTIFACTS_PARAM.page]: null,
        },
        false,
      );
    },
    [writeParams],
  );

  const setPage = useCallback(
    // `replace` is for a correction nobody asked for (clamping a page past the
    // end): pushing it would make the back button return to the page that was
    // just corrected away.
    (page: number, replace = false) => {
      writeParams(
        { [ARTIFACTS_PARAM.page]: page <= 1 ? null : String(page) },
        replace,
      );
    },
    [writeParams],
  );

  const kind = useMemo(
    () => parseKind(searchParams.get(ARTIFACTS_PARAM.kind)),
    [searchParams],
  );

  return {
    searchInput,
    search: urlSearch,
    kind,
    page: parsePage(searchParams.get(ARTIFACTS_PARAM.page)),
    setSearch: setSearchInput,
    setKind,
    setPage,
  };
};
