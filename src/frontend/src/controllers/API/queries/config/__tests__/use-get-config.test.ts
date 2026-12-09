import { act, renderHook } from "@testing-library/react";
import { EventDeliveryType } from "@/constants/enums";
import { useUtilityStore } from "@/stores/utilityStore";

const mockApiGet = jest.fn();
let mockQueryFn: (() => Promise<unknown>) | undefined;

jest.mock("@/controllers/API/api", () => ({
  api: { get: mockApiGet },
}));

jest.mock("@/controllers/API/services/request-processor", () => ({
  UseRequestProcessor: () => ({
    query: (_key: string[], queryFn: () => Promise<unknown>) => {
      mockQueryFn = queryFn;
      return {};
    },
  }),
}));

jest.mock("@/stores/flowStore", () => ({
  recomputeComponentsToUpdateIfNeeded: jest.fn(),
}));

import { useGetConfig } from "../use-get-config";

describe("useGetConfig", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockQueryFn = undefined;
    useUtilityStore.setState({
      catalogGovernanceEnabled: false,
      substituteOutdatedComponentCode: true,
      vectorStoreConfigLoaded: false,
      localVectorStoreAvailable: true,
      defaultVectorStoreBackend: undefined,
      configuredVectorStoreBackends: [],
    });
  });

  it.each(["opensearch", undefined])(
    "marks vector-store config ready after a full response with default %s",
    async (backend) => {
      mockApiGet.mockResolvedValue({
        data: {
          type: "full",
          max_file_size_upload: 100,
          local_vector_store_available: false,
          default_vector_store_backend: backend,
          configured_vector_store_backends: ["postgres", "opensearch"],
        },
      });
      renderHook(() => useGetConfig());
      expect(useUtilityStore.getState()).toMatchObject({
        vectorStoreConfigLoaded: false,
      });
      await act(async () => {
        await mockQueryFn?.();
      });
      expect(useUtilityStore.getState()).toMatchObject({
        vectorStoreConfigLoaded: true,
        localVectorStoreAvailable: false,
        defaultVectorStoreBackend: backend,
        configuredVectorStoreBackends: ["postgres", "opensearch"],
      });
    },
  );

  it.each([
    [10, 10 * 1024 * 1024],
    [undefined, 100 * 1024 * 1024],
  ])(
    "stores the public upload limit %p as %p bytes",
    async (publicLimit, expected) => {
      mockApiGet.mockResolvedValue({
        data: {
          type: "public",
          max_file_size_upload: 100,
          public_max_file_size_upload: publicLimit,
        },
      });

      renderHook(() => useGetConfig());
      await act(async () => {
        await mockQueryFn?.();
      });

      expect(useUtilityStore.getState().publicMaxFileSizeUpload).toBe(expected);
    },
  );

  it("stores component-policy and catalog flags from public config", async () => {
    mockApiGet.mockResolvedValue({
      data: {
        type: "public",
        frontend_timeout: 30,
        max_file_size_upload: 100,
        event_delivery: EventDeliveryType.STREAMING,
        voice_mode_available: false,
        allow_custom_components: true,
        substitute_outdated_component_code: false,
        catalog_governance_enabled: true,
        mcp_base_url: "",
        enable_extension_reload: false,
      },
    });

    renderHook(() => useGetConfig());

    await act(async () => {
      await mockQueryFn?.();
    });

    expect(useUtilityStore.getState().catalogGovernanceEnabled).toBe(true);
    expect(useUtilityStore.getState().substituteOutdatedComponentCode).toBe(
      false,
    );
    expect(useUtilityStore.getState()).toMatchObject({
      vectorStoreConfigLoaded: false,
    });
  });

  it.each([
    [true, true],
    [false, false],
    // A server older than the run inspector writes no records the canvas reads.
    [undefined, false],
  ])(
    "stores native_tracing_enabled %p from full config as %p",
    async (flag, expected) => {
      useUtilityStore.setState({ nativeTracingEnabled: !expected });
      mockApiGet.mockResolvedValue({
        data: {
          type: "full",
          max_file_size_upload: 100,
          native_tracing_enabled: flag,
        },
      });

      renderHook(() => useGetConfig());
      await act(async () => {
        await mockQueryFn?.();
      });

      expect(useUtilityStore.getState().nativeTracingEnabled).toBe(expected);
    },
  );

  it("defaults trusted outdated-component substitution on for older config responses", async () => {
    useUtilityStore.setState({ substituteOutdatedComponentCode: false });
    mockApiGet.mockResolvedValue({
      data: {
        type: "public",
        frontend_timeout: 30,
        max_file_size_upload: 100,
        event_delivery: EventDeliveryType.STREAMING,
        voice_mode_available: false,
        allow_custom_components: false,
        catalog_governance_enabled: false,
        mcp_base_url: "",
        enable_extension_reload: false,
      },
    });

    renderHook(() => useGetConfig());

    await act(async () => {
      await mockQueryFn?.();
    });

    expect(useUtilityStore.getState().substituteOutdatedComponentCode).toBe(
      true,
    );
  });
});
