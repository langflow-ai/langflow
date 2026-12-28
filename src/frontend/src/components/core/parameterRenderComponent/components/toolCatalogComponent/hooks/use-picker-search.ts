import { useEffect, useMemo, useRef, useState } from "react";
import { rankToolOptions } from "../helpers/ranking";
import type { CatalogOption, CatalogOptionGroup } from "../tool-catalog.types";

/**
 * Picker search state. Ranking and the highlighted item are ours, not cmdk's:
 * cmdk 1.1 sorts on top of the previous keystroke's DOM order and skips
 * disabled items, so ties and the highlight drifted while typing.
 */
export function usePickerSearch(groups: CatalogOptionGroup[], isIdle: boolean) {
  const [search, setSearch] = useState("");
  const [value, setValue] = useState("");
  const listRef = useRef<HTMLDivElement>(null);
  const isSearching = search.trim() !== "";

  const ranked: CatalogOption[] = useMemo(
    () =>
      isSearching
        ? rankToolOptions(groups, search)
        : groups.flatMap((group) => group.options),
    [groups, search, isSearching],
  );
  const firstValue = ranked[0]?.componentType ?? "";

  // A new query, new results or the end of an attach highlights the best
  // match and shows it: the list may be scrolled mid-way from before.
  useEffect(() => {
    if (!isIdle) return;
    setValue(firstValue);
    if (listRef.current) listRef.current.scrollTop = 0;
  }, [search, firstValue, isIdle]);

  return { search, setSearch, isSearching, ranked, value, setValue, listRef };
}
