import { renderHook } from "@testing-library/react";
import type { RestrictedIntegrationProviderRead } from "@/controllers/API/queries/connections/types";
import { useSidebarIntegrationAvailability } from "../useSidebarIntegrationAvailability";
import { useSidebarRestrictedProviders } from "../useSidebarRestrictedProviders";

const mockUseIntegrationAvailability = jest.fn();
jest.mock(
  "@/controllers/API/queries/connections/use-integration-availability",
  () => ({
    useIntegrationAvailability: (...args: unknown[]) =>
      mockUseIntegrationAvailability(...args),
  }),
);

let mockCurrentFlowId = "";
jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (selector: (state: { currentFlowId: string }) => unknown) =>
    selector({ currentFlowId: mockCurrentFlowId }),
}));

const mockFlags = { ENABLE_INTEGRATIONS: true };
jest.mock("@/customization/feature-flags", () => ({
  get ENABLE_INTEGRATIONS() {
    return mockFlags.ENABLE_INTEGRATIONS;
  },
}));

const restricted = (
  provider_id: string,
  display_name: string,
): RestrictedIntegrationProviderRead => ({
  provider_id,
  display_name,
  icon: null,
  reason: "organization_policy",
});

const JIRA = restricted("jira", "Jira Cloud");
const SERVICENOW = restricted("servicenow", "ServiceNow");

beforeEach(() => {
  mockUseIntegrationAvailability.mockReset();
  mockUseIntegrationAvailability.mockReturnValue({
    available: new Map(),
    restricted: [JIRA, SERVICENOW],
  });
  mockCurrentFlowId = "flow-1";
  mockFlags.ENABLE_INTEGRATIONS = true;
});

describe("useSidebarIntegrationAvailability", () => {
  it("reads the catalog for the open flow", () => {
    renderHook(() => useSidebarIntegrationAvailability());

    expect(mockUseIntegrationAvailability).toHaveBeenCalledWith(
      { flowId: "flow-1" },
      { enabled: true },
    );
  });

  it("waits for the flow id instead of spending an unscoped read", () => {
    mockCurrentFlowId = "";

    renderHook(() => useSidebarIntegrationAvailability());

    expect(mockUseIntegrationAvailability).toHaveBeenCalledWith(undefined, {
      enabled: false,
    });
  });

  it("reads nothing while the integrations kill switch is off", () => {
    mockFlags.ENABLE_INTEGRATIONS = false;

    renderHook(() => useSidebarIntegrationAvailability());

    expect(mockUseIntegrationAvailability).toHaveBeenCalledWith(
      { flowId: "flow-1" },
      { enabled: false },
    );
  });
});

describe("useSidebarRestrictedProviders", () => {
  it("lists every turned-off integration when there is no search", () => {
    const { result } = renderHook(() =>
      useSidebarRestrictedProviders({ search: "", isFilteringByPort: false }),
    );

    expect(result.current).toEqual([JIRA, SERVICENOW]);
  });

  it("keeps only the ones a search names, so a search explains a gap", () => {
    const { result } = renderHook(() =>
      useSidebarRestrictedProviders({
        search: "jira",
        isFilteringByPort: false,
      }),
    );

    expect(result.current).toEqual([JIRA]);
  });

  it("hides them while the sidebar is filtered by a port", () => {
    const { result } = renderHook(() =>
      useSidebarRestrictedProviders({ search: "", isFilteringByPort: true }),
    );

    expect(result.current).toEqual([]);
  });

  it("keeps the same list between renders", () => {
    const { result, rerender } = renderHook(() =>
      useSidebarRestrictedProviders({
        search: "jira",
        isFilteringByPort: false,
      }),
    );
    const first = result.current;

    rerender();

    expect(result.current).toBe(first);
  });
});
