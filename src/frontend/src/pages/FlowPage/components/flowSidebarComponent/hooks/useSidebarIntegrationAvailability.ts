import { useIntegrationAvailability } from "@/controllers/API/queries/connections/use-integration-availability";
import { ENABLE_INTEGRATIONS } from "@/customization/feature-flags";
import useFlowsManagerStore from "@/stores/flowsManagerStore";

/**
 * Integration availability for the flow open in the builder.
 *
 * Scoped to the same flow id the connection field uses, so the sidebar and the
 * canvas share one cache entry. Nothing is read while the integrations kill
 * switch is off (connection-backed components are hidden then) or before the
 * flow id is known, which would cost an unscoped read that is thrown away.
 */
export function useSidebarIntegrationAvailability() {
  const currentFlowId = useFlowsManagerStore((state) => state.currentFlowId);
  return useIntegrationAvailability(
    currentFlowId ? { flowId: currentFlowId } : undefined,
    { enabled: ENABLE_INTEGRATIONS && Boolean(currentFlowId) },
  );
}
