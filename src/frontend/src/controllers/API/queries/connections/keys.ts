import {
  type ProviderScopeParams,
  providerScopeQueryKey,
} from "../../helpers/provider-scope";

/**
 * Query keys for connections and the integration catalog.
 *
 * Exported so a distribution that adds its own connection surfaces invalidates
 * the same cache entries this one reads, instead of guessing at key shapes.
 */
export const connectionsKeys = {
  all: ["connections"] as const,
  list: (provider?: string) =>
    [...connectionsKeys.all, "list", provider ?? "*"] as const,
  one: (id: string) => [...connectionsKeys.all, "one", id] as const,
  // An unscoped read keeps its original key, so a cache entry another
  // distribution reads or seeds by this shape still matches.
  integrations: (
    provider?: string,
    includeBlocked?: boolean,
    scope?: ProviderScopeParams,
  ) =>
    [
      ...connectionsKeys.all,
      "integrations",
      provider ?? "*",
      includeBlocked ? "with-blocked" : "visible",
      ...(scope?.flowId || scope?.projectId
        ? providerScopeQueryKey(scope)
        : []),
    ] as const,
  effectivePolicy: () =>
    [...connectionsKeys.all, "policy", "effective"] as const,
  registrations: (provider?: string) =>
    [
      ...connectionsKeys.all,
      "oauth",
      "registrations",
      provider ?? "*",
    ] as const,
  savedRegistrations: () =>
    [...connectionsKeys.all, "oauth", "saved-registrations"] as const,
} as const;
