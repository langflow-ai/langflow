import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { AxiosError } from "axios";
import type { ReactNode } from "react";

const mockPatch = jest.fn();
const mockDelete = jest.fn();

jest.mock("@/controllers/API/api", () => ({
  api: {
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}));
jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: jest.fn(() => "/api/v1/artifacts"),
}));

import { useDeletePlaygroundArtifact } from "../use-delete-playground-artifact";
import { PLAYGROUND_ARTIFACTS_QUERY_KEY } from "../use-get-playground-artifacts";
import { usePatchPlaygroundArtifact } from "../use-patch-playground-artifact";

const axiosError = (status: number): AxiosError => {
  const error = new AxiosError("request failed");
  error.response = {
    status,
    data: {},
    headers: {},
    statusText: "",
  } as AxiosError["response"];
  return error;
};

let queryClient: QueryClient;

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
);

describe("usePatchPlaygroundArtifact", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    queryClient = new QueryClient({
      defaultOptions: { queries: { gcTime: 0 } },
    });
  });

  it("sends the title as the PATCH body for that artifact", async () => {
    mockPatch.mockResolvedValue({ data: { id: "art-1", title: "Q3 sales" } });
    const { result } = renderHook(() => usePatchPlaygroundArtifact(), {
      wrapper,
    });

    result.current.mutate({ artifactId: "art-1", title: "Q3 sales" });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockPatch).toHaveBeenCalledWith("/api/v1/artifacts/art-1", {
      title: "Q3 sales",
    });
  });

  it("invalidates the gallery so the new title shows without a reload", async () => {
    mockPatch.mockResolvedValue({ data: { id: "art-1", title: "Q3 sales" } });
    const invalidate = jest.spyOn(queryClient, "invalidateQueries");
    const { result } = renderHook(() => usePatchPlaygroundArtifact(), {
      wrapper,
    });

    result.current.mutate({ artifactId: "art-1", title: "Q3 sales" });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(invalidate).toHaveBeenCalledWith({
      queryKey: [PLAYGROUND_ARTIFACTS_QUERY_KEY],
    });
  });

  it("reports a rejected title instead of retrying it", async () => {
    mockPatch.mockRejectedValue(axiosError(422));
    const { result } = renderHook(() => usePatchPlaygroundArtifact(), {
      wrapper,
    });

    result.current.mutate({ artifactId: "art-1", title: "   " });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(mockPatch).toHaveBeenCalledTimes(1);
  });
});

describe("useDeletePlaygroundArtifact", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    queryClient = new QueryClient({
      defaultOptions: { queries: { gcTime: 0 } },
    });
  });

  it("deletes the artifact by id", async () => {
    mockDelete.mockResolvedValue({ status: 204 });
    const { result } = renderHook(() => useDeletePlaygroundArtifact(), {
      wrapper,
    });

    result.current.mutate({ artifactId: "art-1" });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockDelete).toHaveBeenCalledWith("/api/v1/artifacts/art-1");
  });

  it("does not retry an artifact that is already gone", async () => {
    mockDelete.mockRejectedValue(axiosError(404));
    const { result } = renderHook(() => useDeletePlaygroundArtifact(), {
      wrapper,
    });

    result.current.mutate({ artifactId: "gone" });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(mockDelete).toHaveBeenCalledTimes(1);
  });
});
