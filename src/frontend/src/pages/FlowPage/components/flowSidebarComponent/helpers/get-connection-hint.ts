import type { AvailableIntegrationProvider } from "@/controllers/API/queries/connections/use-integration-availability";
import type { APIClassType } from "@/types/api";
import { isConnectionRefField } from "@/utils/connection-ref-gate";

/** Why a sidebar row deserves a note, without ever disabling it. */
export interface ConnectionHint {
  kind: "needs_connection";
  providerId: string;
  providerName: string;
}

/**
 * Returns a hint when the component cannot run until the builder adds a
 * connection: it has a required `connection_ref` field, and the catalog says
 * the builder can see no connection for that provider.
 *
 * Returns null when the provider is missing from `available`. That covers a
 * bundle without a manifest, a catalog that is still loading or failed, and a
 * provider that policy turned off, so the sidebar never guesses a state.
 */
export function getConnectionHint(
  component: APIClassType | undefined,
  available: ReadonlyMap<string, AvailableIntegrationProvider>,
): ConnectionHint | null {
  for (const field of Object.values(component?.template ?? {})) {
    if (typeof field !== "object" || field === null) continue;
    if (!isConnectionRefField(field) || field.required !== true) continue;
    // The provider id is a wire prop of the field, which InputFieldType does
    // not declare, so it is read through this one narrow view.
    const providerId = (field as { provider?: unknown }).provider;
    if (typeof providerId !== "string") continue;
    const provider = available.get(providerId);
    if (provider && provider.connectionCount === 0) {
      return {
        kind: "needs_connection",
        providerId,
        providerName: provider.displayName,
      };
    }
  }
  return null;
}
