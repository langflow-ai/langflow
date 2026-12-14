import { act, renderHook, waitFor } from "@testing-library/react";
import type { AxiosError } from "axios";
import type { ChangeEvent } from "react";
import { useState } from "react";
import {
  FS_ERROR_TEXT,
  SN_ERROR_TEXT,
} from "@/constants/file-upload-constants";
import { useChatFileUpload } from "@/shared/hooks/use-chat-file-upload";
import type { FilePreviewType } from "@/types/components";

const mutateMock = jest.fn();
const setErrorDataMock = jest.fn();
const validateFileSizeMock = jest.fn();
const isAllowedChatAttachmentFileMock = jest.fn();

jest.mock("@/controllers/API/queries/files/use-post-upload-file", () => ({
  usePostUploadFile: () => ({
    mutate: mutateMock,
  }),
}));

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (
    selector: (state: { setErrorData: typeof setErrorDataMock }) => unknown,
  ) => selector({ setErrorData: setErrorDataMock }),
}));

const fileSizeValidatorRouteMock = jest.fn();

jest.mock("@/shared/hooks/use-file-size-validator", () => ({
  __esModule: true,
  default: (isPublic?: boolean) => {
    fileSizeValidatorRouteMock(isPublic);
    return { validateFileSize: validateFileSizeMock };
  },
}));

jest.mock("@/utils/file-validation", () => ({
  isAllowedChatAttachmentFile: (file: File) =>
    isAllowedChatAttachmentFileMock(file),
}));

let onSharedPlayground = false;
let signedInUserId: string | undefined;
const FLOW_OWNER_ID = "owner-1";

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector: (state: { playgroundPage: boolean }) => unknown) =>
    selector({ playgroundPage: onSharedPlayground }),
}));

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (
    selector: (state: { currentFlow: { user_id: string } }) => unknown,
  ) => selector({ currentFlow: { user_id: FLOW_OWNER_ID } }),
}));

jest.mock("@/stores/authStore", () => ({
  __esModule: true,
  default: (
    selector: (state: { userData: { id: string } | null }) => unknown,
  ) => selector({ userData: signedInUserId ? { id: signedInUserId } : null }),
}));

let enableFilesOnPlayground = true;

jest.mock("@/customization/feature-flags", () => ({
  get ENABLE_FILES_ON_PLAYGROUND() {
    return enableFilesOnPlayground;
  },
}));

function makeFileList(file: File): FileList {
  if (typeof DataTransfer !== "undefined") {
    const dataTransfer = new DataTransfer();
    dataTransfer.items.add(file);
    return dataTransfer.files;
  }

  const fallback = {
    0: file,
    length: 1,
    item: (index: number) => (index === 0 ? file : null),
  };
  return fallback as unknown as FileList;
}

describe("useChatFileUpload", () => {
  beforeEach(() => {
    mutateMock.mockReset();
    setErrorDataMock.mockReset();
    validateFileSizeMock.mockReset();
    isAllowedChatAttachmentFileMock.mockReset();

    isAllowedChatAttachmentFileMock.mockReturnValue(true);
    enableFilesOnPlayground = true;
    onSharedPlayground = false;
    signedInUserId = undefined;
    fileSizeValidatorRouteMock.mockReset();
  });

  it("happy path: uploads and updates files state", async () => {
    mutateMock.mockImplementation(
      (
        _variables: unknown,
        options: {
          onSuccess: (data: { file_path: string }) => void;
        },
      ) => {
        options.onSuccess({ file_path: "flow123/uploads/a.png" });
      },
    );

    const { result } = renderHook(() => {
      const [files, setFiles] = useState<FilePreviewType[]>([]);
      const { handleFiles } = useChatFileUpload({
        currentFlowId: "flow123",
        setFiles,
      });
      return { files, handleFiles };
    });

    const file = new File(["content"], "a.png", { type: "image/png" });

    act(() => {
      result.current.handleFiles(makeFileList(file));
    });

    await waitFor(() => {
      expect(result.current.files).toHaveLength(1);
      const entry = result.current.files[0] as {
        file: File;
        loading: boolean;
        error: boolean;
        path?: string;
      };
      expect(entry.file.name).toBe("a.png");
      expect(entry.loading).toBe(false);
      expect(entry.error).toBe(false);
      expect(entry.path).toBe("flow123/uploads/a.png");
    });
  });

  function renderWithUploadError(error: AxiosError<{ detail?: unknown }>) {
    mutateMock.mockImplementation(
      (
        _variables: unknown,
        options: {
          onError: (error: AxiosError<{ detail?: unknown }>) => void;
        },
      ) => {
        options.onError(error);
      },
    );

    const { result } = renderHook(() => {
      const [files, setFiles] = useState<FilePreviewType[]>([]);
      const { handleFiles } = useChatFileUpload({
        currentFlowId: "flow123",
        setFiles,
      });
      return { files, handleFiles };
    });

    act(() => {
      result.current.handleFiles(makeFileList(new File([""], "notes.txt")));
    });

    return result;
  }

  function expectErroredChip(files: FilePreviewType[]) {
    expect(files).toHaveLength(1);
    const entry = files[0] as { loading: boolean; error: boolean };
    expect(entry.loading).toBe(false);
    expect(entry.error).toBe(true);
  }

  it("should show the server detail and mark the chip errored when upload returns 400 with detail", async () => {
    const result = renderWithUploadError({
      response: { status: 400, data: { detail: "Empty file not allowed" } },
    } as unknown as AxiosError<{ detail?: unknown }>);

    await waitFor(() => {
      expectErroredChip(result.current.files);
      expect(setErrorDataMock).toHaveBeenCalledWith({
        title: "Error uploading file",
        list: ["Empty file not allowed"],
      });
    });
  });

  it.each([
    ["no response (network error)", { message: "Network Error" }],
    ["500 without detail", { response: { status: 500, data: {} } }],
    ["blank detail", { response: { status: 400, data: { detail: "  " } } }],
    [
      "non-string detail",
      { response: { status: 422, data: { detail: [{ msg: "bad" }] } } },
    ],
  ])(
    "should keep the extension text and mark the chip errored when error has %s",
    async (_label, error) => {
      const result = renderWithUploadError(
        error as unknown as AxiosError<{ detail?: unknown }>,
      );

      await waitFor(() => {
        expectErroredChip(result.current.files);
        expect(setErrorDataMock).toHaveBeenCalledWith({
          title: "Error uploading file",
          list: [
            "Please ensure your file has one of the following extensions:",
            SN_ERROR_TEXT,
          ],
        });
      });
    },
  );

  it("validation path: rejects disallowed file types before upload", () => {
    isAllowedChatAttachmentFileMock.mockReturnValue(false);

    const { result } = renderHook(() => {
      const [, setFiles] = useState<FilePreviewType[]>([]);
      const { handleFiles } = useChatFileUpload({
        currentFlowId: "flow123",
        setFiles,
      });
      return { handleFiles };
    });

    act(() => {
      result.current.handleFiles(makeFileList(new File(["x"], "a.exe")));
    });

    expect(mutateMock).not.toHaveBeenCalled();
    expect(setErrorDataMock).toHaveBeenCalledWith({
      title: "Error uploading file",
      list: [FS_ERROR_TEXT, SN_ERROR_TEXT],
    });
  });

  it("size path: oversized file is rejected (validateFileSize throws)", () => {
    validateFileSizeMock.mockImplementation(() => {
      throw new Error("Too large");
    });

    const { result } = renderHook(() => {
      const [, setFiles] = useState<FilePreviewType[]>([]);
      const { handleFiles } = useChatFileUpload({
        currentFlowId: "flow123",
        setFiles,
      });
      return { handleFiles };
    });

    act(() => {
      result.current.handleFiles(makeFileList(new File(["x"], "a.png")));
    });

    expect(mutateMock).not.toHaveBeenCalled();
    expect(setErrorDataMock).toHaveBeenCalledWith({ title: "Too large" });
  });

  it("clipboard path: handles paste events with files", async () => {
    mutateMock.mockImplementation(
      (
        _variables: unknown,
        options: {
          onSuccess: (data: { file_path: string }) => void;
        },
      ) => {
        options.onSuccess({ file_path: "flow123/uploads/paste.png" });
      },
    );

    const { result } = renderHook(() => {
      const [files, setFiles] = useState<FilePreviewType[]>([]);
      const { handleFileChange } = useChatFileUpload({
        currentFlowId: "flow123",
        setFiles,
      });
      return { files, handleFileChange };
    });

    const pastedFile = new File(["x"], "paste.png", { type: "image/png" });

    const fakeClipboardEvent = {
      clipboardData: {
        items: [
          {
            getAsFile: () => pastedFile,
          },
        ],
      },
    } as unknown as ClipboardEvent;

    act(() => {
      result.current.handleFileChange(fakeClipboardEvent);
    });

    await waitFor(() => {
      expect(result.current.files).toHaveLength(1);
      const entry = result.current.files[0] as { path?: string };
      expect(entry.path).toBe("flow123/uploads/paste.png");
    });
  });

  it("empty currentFlowId: still calls mutate with an empty id", async () => {
    mutateMock.mockImplementation(
      (
        variables: { file: File; id: string },
        options: {
          onSuccess: (data: { file_path: string }) => void;
        },
      ) => {
        expect(variables.id).toBe("");
        options.onSuccess({ file_path: "uploads/empty-flow.png" });
      },
    );

    const { result } = renderHook(() => {
      const [files, setFiles] = useState<FilePreviewType[]>([]);
      const { handleFiles } = useChatFileUpload({
        currentFlowId: "",
        setFiles,
      });
      return { files, handleFiles };
    });

    act(() => {
      result.current.handleFiles(makeFileList(new File(["x"], "a.png")));
    });

    await waitFor(() => {
      expect(result.current.files).toHaveLength(1);
    });
  });

  it("stale-state safety: multiple uploads append rather than overwrite", async () => {
    mutateMock.mockImplementation(
      (
        _variables: unknown,
        options: {
          onSuccess: (data: { file_path: string }) => void;
        },
      ) => {
        options.onSuccess({ file_path: "uploads/ok.png" });
      },
    );

    const { result } = renderHook(() => {
      const [files, setFiles] = useState<FilePreviewType[]>([]);
      const { handleFiles } = useChatFileUpload({
        currentFlowId: "flow123",
        setFiles,
      });
      return { files, handleFiles };
    });

    act(() => {
      result.current.handleFiles(makeFileList(new File(["x"], "a.png")));
      result.current.handleFiles(makeFileList(new File(["y"], "b.png")));
    });

    await waitFor(() => {
      expect(result.current.files).toHaveLength(2);
    });
  });

  it("playground gating: when uploads disabled it clears input value and does nothing", () => {
    enableFilesOnPlayground = false;

    const { result } = renderHook(() => {
      const [, setFiles] = useState<FilePreviewType[]>([]);
      const { handleFileChange } = useChatFileUpload({
        currentFlowId: "flow123",
        setFiles,
        playgroundPage: true,
      });
      return { handleFileChange };
    });

    const input = document.createElement("input");
    input.value = "should-clear";

    const changeEvent = {
      target: input,
    } as unknown as ChangeEvent<HTMLInputElement>;

    act(() => {
      result.current.handleFileChange(changeEvent);
    });

    expect(input.value).toBe("");
    expect(mutateMock).not.toHaveBeenCalled();
    expect(setErrorDataMock).not.toHaveBeenCalled();
  });

  it.each([
    ["the editor, as the owner", false, FLOW_OWNER_ID, false],
    ["the shareable playground, signed out", true, undefined, true],
    ["the shareable playground, as another user", true, "user-2", true],
    ["the shareable playground, as the owner", true, FLOW_OWNER_ID, false],
  ])(
    "on %s, uploads through the public route: %p %p %p",
    (_where, sharedPlayground, userId, isPublic) => {
      onSharedPlayground = sharedPlayground;
      signedInUserId = userId;

      const { result } = renderHook(() => {
        const [, setFiles] = useState<FilePreviewType[]>([]);
        return useChatFileUpload({ currentFlowId: "flow123", setFiles });
      });

      act(() => {
        result.current.handleFiles(
          makeFileList(
            new File(["notes"], "notes.txt", { type: "text/plain" }),
          ),
        );
      });

      expect(fileSizeValidatorRouteMock).toHaveBeenLastCalledWith(isPublic);
      expect(mutateMock).toHaveBeenCalledWith(
        expect.objectContaining({ id: "flow123", isPublic }),
        expect.anything(),
      );
    },
  );
});
