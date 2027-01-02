import { usePostUploadFile } from "../use-post-upload-file";

const mockPost = jest.fn();
const mockMutate = jest.fn();

jest.mock("../../../api", () => ({
  api: { post: (...args: unknown[]) => mockPost(...args) },
}));
jest.mock("../../../helpers/constants", () => ({
  getURL: () => "/api/v1/files",
}));
jest.mock("../../../services/request-processor", () => ({
  UseRequestProcessor: () => ({ mutate: mockMutate }),
}));

beforeEach(() => jest.clearAllMocks());

it.each([
  [{}, "/api/v1/files/upload/flow-1"],
  [{ isPublic: false }, "/api/v1/files/upload/flow-1"],
  [{ isPublic: true }, "/api/v1/files/public/upload/flow-1"],
])("uploads %p to %s", async (route, url) => {
  mockPost.mockResolvedValue({ data: { file_path: "flow-flow-1/a.txt" } });
  usePostUploadFile();
  const [, mutation] = mockMutate.mock.calls[0];
  const file = new File(["notes"], "a.txt", { type: "text/plain" });

  expect(await mutation({ file, id: "flow-1", ...route })).toEqual({
    file_path: "flow-flow-1/a.txt",
  });
  expect(mockPost).toHaveBeenCalledWith(url, expect.any(FormData));
});
