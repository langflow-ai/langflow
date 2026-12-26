import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { ReactNode } from "react";
import { useMcpServer } from "../useMcpServer";

// Mock API
const mockGetMCP = jest.fn();
const mockPostInstall = jest.fn();
const mockGetComposerUrl = jest.fn();
const mockGetInstalledMCP = jest.fn();
const mockPatchFlowsMCP = jest.fn();
const mockPatchInstallMCP = jest.fn();
const mockCreateApiKey = jest.fn();

jest.mock("@/controllers/API", () => ({
  getMCP: () => mockGetMCP(),
  postInstall: (client: string, folderId: string) =>
    mockPostInstall(client, folderId),
  createApiKey: (name: string) => mockCreateApiKey(name),
}));

jest.mock("@/controllers/API/queries/mcp", () => ({
  useGetFlowsMCP: () => ({ data: mockGetMCP(), isLoading: false }),
  usePatchFlowsMCP: () => ({ mutate: mockPatchFlowsMCP, isPending: false }),
}));

jest.mock("@/controllers/API/queries/mcp/use-get-composer-url", () => ({
  useGetProjectComposerUrl: () => ({ data: mockGetComposerUrl() }),
}));

jest.mock("@/controllers/API/queries/mcp/use-get-installed-mcp", () => ({
  useGetInstalledMCP: () => ({ data: mockGetInstalledMCP() }),
}));

jest.mock("@/controllers/API/queries/mcp/use-patch-install-mcp", () => ({
  usePatchInstallMCP: () => ({ mutate: mockPatchInstallMCP }),
}));

const mockSetSuccessData = jest.fn();
const mockSetErrorData = jest.fn();

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  // The hook reads the store through selectors, so apply them here.
  default: (selector?: (state: Record<string, unknown>) => unknown) => {
    const state = {
      setSuccessData: mockSetSuccessData,
      setErrorData: mockSetErrorData,
    };
    return selector ? selector(state) : state;
  },
}));

jest.mock("@/stores/authStore", () => ({
  __esModule: true,
  default: () => ({
    apiKey: null,
    autoLogin: false,
  }),
}));

jest.mock("@/stores/foldersStore", () => ({
  useFolderStore: () => ({
    myCollectionId: "test-folder-id",
  }),
}));

jest.mock("@/customization/feature-flags", () => ({
  ENABLE_MCP_COMPOSER: false,
}));

const customGetMCPUrlMock = jest.fn(() => "http://test.com/api");

jest.mock("@/customization/utils/custom-mcp-url", () => ({
  customGetMCPUrl: (...args: unknown[]) => customGetMCPUrlMock(...args),
}));

const createWrapper = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
};

describe("useMcpServer hook", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockGetMCP.mockReturnValue({
      tools: [],
      auth_settings: { auth_type: "none" },
    });
    mockGetInstalledMCP.mockReturnValue([]);
    mockGetComposerUrl.mockReturnValue(null);
  });

  it("initializes with empty data", () => {
    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    expect(result.current.flowsMCPData).toEqual([]);
    expect(result.current.installedMCPData).toEqual([]);
    expect(result.current.installedClients).toEqual([]);
    expect(result.current.loadingMCP).toEqual([]);
  });

  it("computes mcpJson correctly", () => {
    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    expect(result.current.mcpJson).toBeDefined();
    expect(typeof result.current.mcpJson).toBe("string");
    expect(result.current.mcpJson).toContain("mcpServers");
  });

  it("passes selected transport into helpers", () => {
    customGetMCPUrlMock.mockReturnValueOnce("http://test.com/api/streamable");
    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
          selectedTransport: "streamablehttp",
        }),
      { wrapper: createWrapper() },
    );

    expect(customGetMCPUrlMock).toHaveBeenCalledWith(
      "test-project",
      expect.any(Object),
      "streamablehttp",
    );
    expect(result.current.mcpJson).toContain("--transport");
  });

  it("detects auth type correctly", () => {
    mockGetMCP.mockReturnValue({
      tools: [],
      auth_settings: { auth_type: "apikey" },
    });

    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    expect(result.current.authType).toBe("apikey");
    expect(result.current.hasAuthentication).toBe(true);
  });

  it("handles OAuth projects", () => {
    mockGetMCP.mockReturnValue({
      tools: [],
      auth_settings: { auth_type: "oauth" },
    });

    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    expect(result.current.authType).toBe("oauth");
    expect(result.current.hasAuthentication).toBe(true);
  });

  it("provides handleOnNewValue callback", () => {
    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    expect(typeof result.current.handleOnNewValue).toBe("function");
  });

  it("provides generateApiKey callback", () => {
    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    expect(typeof result.current.generateApiKey).toBe("function");
  });

  it("copies to clipboard", () => {
    Object.assign(navigator, {
      clipboard: {
        writeText: jest.fn().mockResolvedValue(undefined),
      },
    });

    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    act(() => {
      result.current.copyToClipboard("test content");
    });

    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("test content");
  });

  describe("handleOnNewValue error toast", () => {
    const renderAndSave = () => {
      const { result } = renderHook(
        () =>
          useMcpServer({
            projectId: "test-project",
            folderName: "test-folder",
            selectedPlatform: "macoslinux",
          }),
        { wrapper: createWrapper() },
      );
      act(() => {
        result.current.handleOnNewValue({
          value: [
            { id: "flow-1", name: "tool", description: "d", status: true },
          ],
        });
      });
    };

    it("shows the server's detail when saving tools fails", () => {
      mockPatchFlowsMCP.mockImplementation((_body, options) => {
        options?.onError?.({
          response: { data: { detail: "MCP server refused the update" } },
        });
      });

      renderAndSave();

      expect(mockPatchFlowsMCP).toHaveBeenCalledTimes(1);
      expect(mockSetErrorData).toHaveBeenCalledWith({
        title: expect.any(String),
        list: ["MCP server refused the update"],
      });
    });

    it("falls back to the error message when there is no string detail", () => {
      mockPatchFlowsMCP.mockImplementation((_body, options) => {
        options?.onError?.({
          response: { data: { detail: [{ msg: "bad" }] } },
          message: "Request failed with status code 422",
        });
      });

      renderAndSave();

      expect(mockSetErrorData).toHaveBeenCalledWith({
        title: expect.any(String),
        list: ["Request failed with status code 422"],
      });
    });

    it("shows no error toast when saving tools succeeds", () => {
      mockPatchFlowsMCP.mockImplementation(() => {});

      renderAndSave();

      expect(mockPatchFlowsMCP).toHaveBeenCalledTimes(1);
      expect(mockSetErrorData).not.toHaveBeenCalled();
    });

    it("does not send auth settings with a tool edit", () => {
      mockPatchFlowsMCP.mockImplementation(() => {});

      renderAndSave();

      expect(mockPatchFlowsMCP.mock.calls[0][0]).not.toHaveProperty(
        "auth_settings",
      );
    });
  });

  it("shows an error and stops waiting when saving auth fails", () => {
    mockPatchFlowsMCP.mockImplementation((_body, options) => {
      options?.onError?.({
        response: { data: { detail: "Auth update refused" } },
      });
    });
    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    act(() => {
      result.current.handleAuthSave({ auth_type: "oauth" });
    });

    expect(mockSetErrorData).toHaveBeenCalledWith({
      title: expect.any(String),
      list: ["Auth update refused"],
    });
    expect(result.current.isWaitingForComposer).toBe(false);
  });

  it("does not show a server error's own text", () => {
    mockPatchFlowsMCP.mockImplementation((_body, options) => {
      options?.onError?.({
        message: "Request failed with status code 500",
        response: {
          status: 500,
          data: {
            detail: 'connection to server at "10.0.0.9" failed [SQL: …]',
          },
        },
      });
    });
    const { result } = renderHook(
      () =>
        useMcpServer({
          projectId: "test-project",
          folderName: "test-folder",
          selectedPlatform: "macoslinux",
        }),
      { wrapper: createWrapper() },
    );

    act(() => {
      result.current.handleAuthSave({ auth_type: "none" });
    });

    expect(mockSetErrorData).toHaveBeenCalledWith({
      title: expect.any(String),
      list: ["Request failed with status code 500"],
    });
  });
});
