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

import { useGetPlaygroundArtifacts } from "../use-get-playground-artifacts";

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

const emptyPage = {
  data: { artifacts: [], total: 0, page: 1, limit: 20, total_pages: 0 },
};

const wrapper = ({ children }: { children: ReactNode }) => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { gcTime: 0 } },
  });
  return (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
};

describe("useGetPlaygroundArtifacts", () => {
  beforeEach(() => jest.clearAllMocks());

  it("sends the page window as limit and offset", async () => {
    mockGet.mockResolvedValue(emptyPage);

    const { result } = renderHook(
      () => useGetPlaygroundArtifacts({ limit: 20, offset: 40 }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith(
      "/api/v1/artifacts?limit=20&offset=40",
    );
  });

  it("sends the search text and the kind filter as query params", async () => {
    mockGet.mockResolvedValue(emptyPage);

    const { result } = renderHook(
      () =>
        useGetPlaygroundArtifacts({
          limit: 20,
          offset: 0,
          search: "sales report",
          kind: "code",
        }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith(
      "/api/v1/artifacts?limit=20&offset=0&search=sales+report&kind=code",
    );
  });

  it("omits filters nobody set rather than sending empty ones", async () => {
    mockGet.mockResolvedValue(emptyPage);

    const { result } = renderHook(
      () => useGetPlaygroundArtifacts({ limit: 20, offset: 0 }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const url = mockGet.mock.calls[0][0] as string;
    expect(url).not.toContain("search=");
    expect(url).not.toContain("kind=");
    expect(url).not.toContain("flow_id=");
  });

  it("returns the page the route shipped, in the order it shipped it", async () => {
    mockGet.mockResolvedValue({
      data: {
        artifacts: [
          { id: "art-2", title: "Newer" },
          { id: "art-1", title: "Older" },
        ],
        total: 2,
        page: 1,
        limit: 20,
        total_pages: 1,
      },
    });

    const { result } = renderHook(
      () => useGetPlaygroundArtifacts({ limit: 20, offset: 0 }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.artifacts.map((row) => row.id)).toEqual([
      "art-2",
      "art-1",
    ]);
  });

  it("does not retry a 422 from an unknown kind", async () => {
    mockGet.mockRejectedValue(axiosError(422));

    const { result } = renderHook(
      // biome-ignore lint/suspicious/noExplicitAny: a kind the server rejects
      () => useGetPlaygroundArtifacts({ kind: "spreadsheet" as any }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(mockGet).toHaveBeenCalledTimes(1);
  });

  it("does not retry a 401", async () => {
    mockGet.mockRejectedValue(axiosError(401));

    const { result } = renderHook(() => useGetPlaygroundArtifacts({}), {
      wrapper,
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(mockGet).toHaveBeenCalledTimes(1);
  });
});
