import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { AxiosError } from "axios";
import type { ReactNode } from "react";

const mockGet = jest.fn();

jest.mock("@/controllers/API/api", () => ({
  api: {
    get: (...args: unknown[]) => mockGet(...args),
  },
}));
jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: jest.fn(() => "/api/v1/artifacts"),
}));

import { useGetPlaygroundArtifact } from "../use-get-playground-artifact";
import { useGetPlaygroundArtifactVersion } from "../use-get-playground-artifact-version";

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

const wrapper = ({ children }: { children: ReactNode }) => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { gcTime: 0 } },
  });
  return (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
};

describe("useGetPlaygroundArtifact", () => {
  beforeEach(() => jest.clearAllMocks());

  it("requests the artifact detail with no paging parameters", async () => {
    mockGet.mockResolvedValue({
      data: { id: "art-1", latest_version: 2, versions: [] },
    });

    const { result } = renderHook(
      () => useGetPlaygroundArtifact({ artifactId: "art-1" }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    // The route takes no page/size: a second argument would send `?page=&size=`
    // to an endpoint that returns the whole version list.
    expect(mockGet).toHaveBeenCalledWith("/api/v1/artifacts/art-1");
    expect(mockGet.mock.calls[0]).toHaveLength(1);
  });

  it("returns the version list as the detail response ships it", async () => {
    mockGet.mockResolvedValue({
      data: {
        id: "art-1",
        latest_version: 2,
        versions: [
          { version: 2, size_bytes: 20, created_at: "2026-01-02T00:00:00Z" },
          { version: 1, size_bytes: 10, created_at: "2026-01-01T00:00:00Z" },
        ],
      },
    });

    const { result } = renderHook(
      () => useGetPlaygroundArtifact({ artifactId: "art-1" }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.versions).toHaveLength(2);
    expect(result.current.data?.versions[0].version).toBe(2);
  });

  it("does not retry a 404", async () => {
    mockGet.mockRejectedValue(axiosError(404));

    const { result } = renderHook(
      () => useGetPlaygroundArtifact({ artifactId: "gone" }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(mockGet).toHaveBeenCalledTimes(1);
  });

  it("does not retry a 401", async () => {
    mockGet.mockRejectedValue(axiosError(401));

    const { result } = renderHook(
      () => useGetPlaygroundArtifact({ artifactId: "art-1" }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(mockGet).toHaveBeenCalledTimes(1);
  });
});

describe("useGetPlaygroundArtifactVersion", () => {
  beforeEach(() => jest.clearAllMocks());

  it("requests the selected version's content", async () => {
    mockGet.mockResolvedValue({ data: { version: 3, content: "<p>x</p>" } });

    const { result } = renderHook(
      () =>
        useGetPlaygroundArtifactVersion({ artifactId: "art-1", version: 3 }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith("/api/v1/artifacts/art-1/versions/3");
  });

  it("keeps the loaded version while the next one is in flight", async () => {
    // One client for the whole hook's life: the shared wrapper above builds a
    // new one per render, which would drop the cache this test is about.
    const queryClient = new QueryClient();
    const stableWrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    mockGet.mockResolvedValueOnce({
      data: { artifact_id: "art-1", version: 1, content: "<p>1</p>" },
    });

    const { result, rerender } = renderHook(
      ({ version }: { version: number }) =>
        useGetPlaygroundArtifactVersion({ artifactId: "art-1", version }),
      { wrapper: stableWrapper, initialProps: { version: 1 } },
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    mockGet.mockImplementationOnce(() => new Promise(() => {}));
    rerender({ version: 2 });

    expect(result.current.data?.version).toBe(1);
    expect(result.current.isPlaceholderData).toBe(true);
    // A skeleton here is the flash QA saw when stepping versions.
    expect(result.current.isLoading).toBe(false);
  });

  it("does not keep another artifact's version as placeholder data", async () => {
    const queryClient = new QueryClient();
    const stableWrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    mockGet.mockResolvedValueOnce({
      data: { artifact_id: "art-1", version: 1, content: "<p>one</p>" },
    });

    const { result, rerender } = renderHook(
      ({ artifactId }: { artifactId: string }) =>
        useGetPlaygroundArtifactVersion({ artifactId, version: 1 }),
      { wrapper: stableWrapper, initialProps: { artifactId: "art-1" } },
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    mockGet.mockImplementationOnce(() => new Promise(() => {}));
    rerender({ artifactId: "art-2" });

    // The panel reads this query from one hook instance, so art-1's body must
    // not survive the switch to art-2 — it would render under art-2's header.
    expect(result.current.data).toBeUndefined();
    expect(result.current.isLoading).toBe(true);
  });

  it("does not retry a 404 version", async () => {
    mockGet.mockRejectedValue(axiosError(404));

    const { result } = renderHook(
      () =>
        useGetPlaygroundArtifactVersion({ artifactId: "art-1", version: 9 }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(mockGet).toHaveBeenCalledTimes(1);
  });
});
