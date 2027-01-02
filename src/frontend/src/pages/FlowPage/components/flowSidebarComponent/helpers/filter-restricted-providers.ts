import type { RestrictedIntegrationProviderRead } from "@/controllers/API/queries/connections/types";
import { normalizeString } from "./normalize-string";

/**
 * The restricted providers that match a sidebar search, by display name or
 * provider id. An empty search matches every provider, so the Bundles section
 * can list them all.
 */
export function filterRestrictedProviders(
  providers: readonly RestrictedIntegrationProviderRead[],
  search: string,
): readonly RestrictedIntegrationProviderRead[] {
  const query = normalizeString(search);
  if (!query) return providers;
  return providers.filter(
    (provider) =>
      normalizeString(provider.display_name).includes(query) ||
      normalizeString(provider.provider_id).includes(query),
  );
}
