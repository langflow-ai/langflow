import { useMemo } from "react";
import type { RestrictedIntegrationProviderRead } from "@/controllers/API/queries/connections/types";
import { filterRestrictedProviders } from "../helpers/filter-restricted-providers";
import { useSidebarIntegrationAvailability } from "./useSidebarIntegrationAvailability";

const NONE: readonly RestrictedIntegrationProviderRead[] = [];

/**
 * The turned-off integrations the sidebar should list: every one when there
 * is no search, the matches when there is. A port or component filter is
 * about handles, which a turned-off integration does not have, so it hides
 * them all.
 */
export function useSidebarRestrictedProviders({
  search,
  isFilteringByPort,
}: {
  search: string;
  isFilteringByPort: boolean;
}): readonly RestrictedIntegrationProviderRead[] {
  const { restricted } = useSidebarIntegrationAvailability();
  return useMemo(
    () =>
      isFilteringByPort ? NONE : filterRestrictedProviders(restricted, search),
    [restricted, search, isFilteringByPort],
  );
}
