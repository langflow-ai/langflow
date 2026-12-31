import type { NodeDataType } from "@/types/flow";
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

const mockPost = jest.fn();
jest.mock("@/controllers/API/api", () => ({
  api: { post: (...args: unknown[]) => mockPost(...args) },
}));

const mockServer = (response: {
  contentType?: string;
  json?: unknown;
  blob?: Blob;
  disposition?: string;
}) => {
  // jsdom's Blob has no text(); browsers do.
  const text = JSON.stringify(response.json);
  const data =
    response.blob ??
    Object.assign(new Blob([text]), { text: () => Promise.resolve(text) });
  mockPost.mockResolvedValue({
    data,
    headers: {
      "content-type": response.contentType,
      "content-disposition": response.disposition,
    },
  });
  return mockPost;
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
    const postMock = mockServer({
      contentType: "application/json",
      json: flow,
    });

    await useGetDownloadFlows().mutateAsync({ ids: ["flow-secret"] });

    expect(postMock).toHaveBeenCalledWith(
      "/api/v1/flows/download/",
      ["flow-secret"],
      expect.objectContaining({ responseType: "blob" }),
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
      mockServer({
        contentType: "application/json; charset=utf-8",
        json: { ...serverFlow(), name },
      });

      await useGetDownloadFlows().mutateAsync({ ids: ["flow-secret"] });

      expect(mockCustomDownloadFlow.mock.calls[0][2]).toBe("flow");
    },
  );

  it("should_clear_file_input_paths_and_keep_server_scrubbed_values", async () => {
    const flow = serverFlow();
    const template = (flow.data!.nodes[0].data as NodeDataType).node!.template;
    template.path = {
      ...template.model_name,
      name: "path",
      type: "file",
      value: "user-1/report.pdf",
    };
    template.api_key.value = null;
    mockServer({ contentType: "application/json", json: flow });

    await useGetDownloadFlows().mutateAsync({ ids: ["flow-secret"] });

    const saved = JSON.parse(mockCustomDownloadFlow.mock.calls[0][1]);
    const savedTemplate = saved.data.nodes[0].data.node.template;
    expect(savedTemplate.path.value).toBe("");
    expect(savedTemplate.api_key.value).toBeNull();
    expect(savedTemplate.model_name.value).toBe("gpt-4o-mini");
  });

  it("should_save_a_flow_with_no_nodes", async () => {
    mockServer({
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
    const postMock = mockServer({
      contentType: "application/x-zip-compressed",
      blob: zip,
      disposition: 'attachment; filename="two.zip"',
    });

    await useGetDownloadFlows().mutateAsync({ ids: ["a", "b"] });

    expect(postMock).toHaveBeenCalledWith(
      "/api/v1/flows/download/",
      ["a", "b"],
      expect.objectContaining({ responseType: "blob" }),
    );
    expect(createObjectURL).toHaveBeenCalledWith(zip);
    expect(mockCustomDownloadFlow).not.toHaveBeenCalled();
  });

  it.each([[["a"]], [["a", "b"]]])(
    "should_throw_and_save_nothing_when_the_server_refuses_%j",
    async (ids) => {
      const refused = new Error("Request failed with status code 403");
      mockPost.mockRejectedValue(refused);

      await expect(useGetDownloadFlows().mutateAsync({ ids })).rejects.toBe(
        refused,
      );
      expect(mockCustomDownloadFlow).not.toHaveBeenCalled();
      expect(createObjectURL).not.toHaveBeenCalled();
    },
  );
});
