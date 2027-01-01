import { RESTRICTED_INTEGRATIONS_GROUP } from "./constants";

/**
 * True while the sidebar is narrowed to components that fit a port or a
 * component. A turned-off integration has no handles to match, so its group
 * is hidden then.
 */
export function isFilteringByPort({
  filterType,
  filterComponent,
  filterEdge,
}: {
  filterType: unknown;
  filterComponent: string;
  filterEdge: readonly unknown[];
}): boolean {
  return (
    filterType !== undefined || filterComponent !== "" || filterEdge.length > 0
  );
}

export interface RestrictedIntegrationsViewInput {
  /** Turned-off providers left after the search and port filters. */
  hasRestrictedProviders: boolean;
  /** Whether the palette itself has anything to show. */
  hasResults: boolean;
  /** Whether any bundle has a component to show. */
  hasBundleItems: boolean;
  /** A typed search, or a port or component filter. */
  hasSearchInput: boolean;
}

export interface RestrictedIntegrationsViewOutput {
  /** Render the sections instead of the "No components found" message. */
  hasSidebarResults: boolean;
  /** Bundles has something to list, counting the turned-off group. */
  hasBundleContent: boolean;
}

/**
 * How the turned-off integrations change what the sidebar renders. They are
 * listed at the end of Bundles, so they count as bundle content. A search
 * that matches only turned-off integrations still has something to say: which
 * integration, and that an administrator turned it off. Without a search the
 * sidebar keeps its own empty state, so an empty catalog still explains
 * itself.
 */
export function getRestrictedIntegrationsView({
  hasRestrictedProviders,
  hasResults,
  hasBundleItems,
  hasSearchInput,
}: RestrictedIntegrationsViewInput): RestrictedIntegrationsViewOutput {
  return {
    hasSidebarResults: hasResults || (hasSearchInput && hasRestrictedProviders),
    hasBundleContent: hasBundleItems || hasRestrictedProviders,
  };
}

/**
 * The categories to open when a search or filter narrows the sidebar: every
 * category with a match, plus the turned-off group when a typed search names
 * one of its integrations, so the reason is in view without another click.
 */
export function getCategoriesToOpen(
  filteredData: Record<string, Record<string, unknown>>,
  {
    search,
    hasRestrictedProviders,
  }: { search: string; hasRestrictedProviders: boolean },
): string[] {
  const categories = Object.keys(filteredData).filter(
    (category) => Object.keys(filteredData[category]).length > 0,
  );
  if (search !== "" && hasRestrictedProviders) {
    categories.push(RESTRICTED_INTEGRATIONS_GROUP);
  }
  return categories;
}
