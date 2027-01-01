import type { AvailableIntegrationProvider } from "@/controllers/API/queries/connections/use-integration-availability";
import type { APIClassType } from "@/types/api";
import { isConnectionRefField } from "@/utils/connection-ref-gate";
import { isTriggerComponent } from "@/utils/trigger-component";

/** Why a sidebar row deserves a note, without ever disabling it. */
export interface ConnectionHint {
  kind: "needs_connection";
  providerId: string;
  providerName: string;
}

/**
 * Returns a hint when the component cannot do its job until the builder adds
 * a connection, and the catalog says the builder can see no connection for
 * that provider. That is the case for:
 *
 * - A component with a required `connection_ref` field.
 * - A trigger with any `connection_ref` field. A provider trigger declares
 *   its field optional so the downstream flow can run by hand, but it cannot
 *   be armed until a connection is chosen.
 *
 * An optional field on any other component does not count: pasted
 * credentials can satisfy it.
 *
 * Returns null when the provider is missing from `available`. That covers a
 * bundle without a manifest, a catalog that is still loading or failed, and a
 * provider that policy turned off, so the sidebar never guesses a state.
 */
export function getConnectionHint(
  component: APIClassType | undefined,
  available: ReadonlyMap<string, AvailableIntegrationProvider>,
): ConnectionHint | null {
  const isTrigger = isTriggerComponent(component);
  for (const field of Object.values(component?.template ?? {})) {
    if (typeof field !== "object" || field === null) continue;
    if (!isConnectionRefField(field)) continue;
    if (field.required !== true && !isTrigger) continue;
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
