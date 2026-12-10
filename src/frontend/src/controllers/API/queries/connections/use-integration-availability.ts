import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import {
  PROVIDER_POLICY_STALE_TIME_MS,
  type ProviderScopeParams,
} from "../../helpers/provider-scope";
import { listIntegrations } from "./api";
import { connectionsKeys } from "./keys";
import type {
  IntegrationListRead,
  RestrictedIntegrationProviderRead,
} from "./types";

/** A provider the caller may use, and how many connections they can see for it. */
export interface AvailableIntegrationProvider {
  providerId: string;
  displayName: string;
  icon: string | null;
  /** Every visible connection, expired and revoked ones included. */
  connectionCount: number;
}

export interface IntegrationAvailability {
  /**
   * Usable providers by id. A provider in neither this map nor `restricted`
   * is unknown: not loaded, or the catalog has not answered. Callers must not
   * guess a state for it.
   */
  available: ReadonlyMap<string, AvailableIntegrationProvider>;
  /** Providers organization policy turned off, in the server's order. */
  restricted: readonly RestrictedIntegrationProviderRead[];
}

const EMPTY_AVAILABILITY: IntegrationAvailability = {
  available: new Map(),
  restricted: [],
};

/** Index one catalog response by provider id. */
export function buildIntegrationAvailability(
  data: IntegrationListRead | undefined,
): IntegrationAvailability {
  if (!data) return EMPTY_AVAILABILITY;
  const available = new Map<string, AvailableIntegrationProvider>();
  for (const provider of data.providers) {
    available.set(provider.provider_id, {
      providerId: provider.provider_id,
      displayName: provider.display_name,
      icon: provider.icon ?? null,
      connectionCount: provider.connection_count,
    });
  }
  return { available, restricted: data.restricted_providers ?? [] };
}

/**
 * The caller's integration catalog for one flow, read once and shared.
 *
 * The sidebar and every connection field on the canvas read this one cache
 * entry, so the shared per-user metadata read limit is not spent per node.
 * Pass the flow scope so a plugin ceiling scoped to a workspace or project
 * gives the same answer here as on that flow's palette.
 */
export function useIntegrationAvailability(
  scope?: ProviderScopeParams,
  options?: { enabled?: boolean },
) {
  const flowId = scope?.flowId;
  const projectId = scope?.projectId;
  const query = useQuery<IntegrationListRead>({
    queryKey: connectionsKeys.integrations(undefined, false, {
      flowId,
      projectId,
    }),
    queryFn: () => listIntegrations({ flowId, projectId }),
    enabled: options?.enabled ?? true,
    staleTime: PROVIDER_POLICY_STALE_TIME_MS,
    // Connection changes invalidate this entry directly; refetching on every
    // focus would only spend the shared read budget.
    refetchOnWindowFocus: false,
    retry: 1,
  });
  const availability = useMemo(
    () => buildIntegrationAvailability(query.data),
    [query.data],
  );
  return { ...availability, query };
}
