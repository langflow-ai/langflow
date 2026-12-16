import { makeSecretFlow } from "@/utils/__tests__/fixtures/secret-flow";
import * as reactflowUtils from "@/utils/reactflowUtils";
import { useGetDownloadFlows } from "../use-get-download-flows";

const mockCustomDownloadFlow = jest.fn();

jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: (key: string, params?: { mode?: string }) =>
    `/api/v1/${key.toLowerCase()}/${params?.mode ?? ""}`,
}));
jest.mock("@/customization/utils/custom-reactFlowUtils", () => ({
  customDownloadFlow: (...args: unknown[]) => mockCustomDownloadFlow(...args),
}));
jest.mock("@/controllers/API/services/request-processor", () => ({
  UseRequestProcessor: () => ({
    mutate: (
      _key: unknown,
      mutation: (payload: unknown) => Promise<unknown>,
    ) => ({ mutateAsync: mutation }),
  }),
}));

const mockFetch = (response: {
  ok?: boolean;
  statusText?: string;
  contentType?: string;
  json?: unknown;
  blob?: Blob;
  disposition?: string;
}) => {
  const headers: Record<string, string | undefined> = {
    "Content-Type": response.contentType,
    "Content-Disposition": response.disposition,
  };
  const fetchMock = jest.fn().mockResolvedValue({
    ok: response.ok ?? true,
    statusText: response.statusText ?? "OK",
    headers: { get: (name: string) => headers[name] ?? null },
    json: () => Promise.resolve(response.json),
    blob: () => Promise.resolve(response.blob),
  });
  global.fetch = fetchMock as unknown as typeof fetch;
  return fetchMock;
};

// The server already scrubbed this flow; what it returns is what gets saved.
const serverFlow = () => makeSecretFlow({ name: "Server flow" });

describe("useGetDownloadFlows", () => {
  let createObjectURL: jest.Mock;

  beforeEach(() => {
    jest.clearAllMocks();
    createObjectURL = jest.fn(() => "blob:zip");
    URL.createObjectURL = createObjectURL;
    URL.revokeObjectURL = jest.fn();
  });

  it("should_post_one_id_to_the_server_download_and_save_its_json_unchanged", async () => {
    const removeApiKeysSpy = jest.spyOn(reactflowUtils, "removeApiKeys");
    const flow = serverFlow();
    const fetchMock = mockFetch({
      contentType: "application/json",
      json: flow,
    });

    await useGetDownloadFlows().mutateAsync({ ids: ["flow-secret"] });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/flows/download/",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify(["flow-secret"]),
      }),
    );
    expect(mockCustomDownloadFlow).toHaveBeenCalledTimes(1);
    const [, json, filename] = mockCustomDownloadFlow.mock.calls[0];
    expect(filename).toBe("Server flow");
    expect(JSON.parse(json)).toEqual(flow);
    expect(removeApiKeysSpy).not.toHaveBeenCalled();
    expect(createObjectURL).not.toHaveBeenCalled();
    removeApiKeysSpy.mockRestore();
  });

  it.each([
    ["missing", undefined],
    ["blank", "   "],
  ])(
    "should_name_the_file_flow_when_the_server_name_is_%s",
    async (_label, name) => {
      mockFetch({
        contentType: "application/json; charset=utf-8",
        json: { ...serverFlow(), name },
      });

      await useGetDownloadFlows().mutateAsync({ ids: ["flow-secret"] });

      expect(mockCustomDownloadFlow.mock.calls[0][2]).toBe("flow");
    },
  );

  it("should_save_a_flow_with_no_nodes", async () => {
    mockFetch({
      contentType: "application/json",
      json: { id: "empty", name: "Empty", data: { nodes: [], edges: [] } },
    });

    await useGetDownloadFlows().mutateAsync({ ids: ["empty"] });

    expect(JSON.parse(mockCustomDownloadFlow.mock.calls[0][1]).data).toEqual({
      nodes: [],
      edges: [],
    });
  });

  it("should_save_the_server_zip_when_many_flows_are_downloaded", async () => {
    const zip = new Blob(["zip-bytes"]);
    const fetchMock = mockFetch({
      contentType: "application/x-zip-compressed",
      blob: zip,
      disposition: 'attachment; filename="two.zip"',
    });

    await useGetDownloadFlows().mutateAsync({ ids: ["a", "b"] });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/flows/download/",
      expect.objectContaining({ body: JSON.stringify(["a", "b"]) }),
    );
    expect(createObjectURL).toHaveBeenCalledWith(zip);
    expect(mockCustomDownloadFlow).not.toHaveBeenCalled();
  });

  it.each([[["a"]], [["a", "b"]]])(
    "should_throw_and_save_nothing_when_the_server_refuses_%j",
    async (ids) => {
      mockFetch({ ok: false, statusText: "Forbidden" });

      await expect(useGetDownloadFlows().mutateAsync({ ids })).rejects.toThrow(
        "Failed to download flows: Forbidden",
      );
      expect(mockCustomDownloadFlow).not.toHaveBeenCalled();
      expect(createObjectURL).not.toHaveBeenCalled();
    },
  );
});
