import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

const mockAddFlow = jest.fn();
const mockNavigate = jest.fn();
let mockFoldersFetched = true;

jest.mock("@/hooks/flows/use-add-flow", () => ({
  __esModule: true,
  default: () => mockAddFlow,
}));

jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => mockNavigate,
}));

jest.mock("@/controllers/API/queries/folders/use-get-folders", () => ({
  useGetFoldersQuery: () => ({ isFetched: mockFoldersFetched }),
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: () => null,
}));

import ImportFlowPage from "../index";

const FLOW_URL = "https://docs.langflow.org/files/flow.json";
const FLOW = {
  name: "Evaluate and Remediate",
  description: "",
  data: { nodes: [{ id: "a" }, { id: "b" }], edges: [] },
};

function mockFetch(body: string, ok = true) {
  const fetchMock = jest.fn().mockResolvedValue({
    ok,
    headers: { get: () => null },
    text: async () => body,
  });
  global.fetch = fetchMock as unknown as typeof fetch;
  return fetchMock;
}

function renderPage(search: string) {
  return render(
    <MemoryRouter initialEntries={[`/import${search}`]}>
      <ImportFlowPage />
    </MemoryRouter>,
  );
}

const importUrl = (url: string) => `?url=${encodeURIComponent(url)}`;

describe("ImportFlowPage", () => {
  beforeEach(() => {
    mockAddFlow.mockReset();
    mockNavigate.mockReset();
    mockFoldersFetched = true;
  });

  it("shows the flow and its source, and imports nothing before confirmation", async () => {
    mockFetch(JSON.stringify(FLOW));

    renderPage(importUrl(FLOW_URL));

    expect(await screen.findByTestId("import-flow-name")).toHaveTextContent(
      "Evaluate and Remediate",
    );
    expect(screen.getByTestId("import-flow-source")).toHaveTextContent(
      FLOW_URL,
    );
    expect(screen.getByTestId("import-flow-components")).toHaveTextContent("2");
    expect(mockAddFlow).not.toHaveBeenCalled();
  });

  it("creates the flow and opens it after confirmation", async () => {
    mockFetch(JSON.stringify(FLOW));
    mockAddFlow.mockResolvedValue("flow-id");

    renderPage(importUrl(FLOW_URL));
    fireEvent.click(await screen.findByTestId("import-flow-confirm"));

    await waitFor(() =>
      expect(mockNavigate).toHaveBeenCalledWith("/flow/flow-id", {
        replace: true,
      }),
    );
    expect(mockAddFlow).toHaveBeenCalledTimes(1);
    expect(mockAddFlow).toHaveBeenCalledWith({ flow: FLOW });
  });

  it("creates one flow when the confirmation is clicked twice", async () => {
    mockFetch(JSON.stringify(FLOW));
    mockAddFlow.mockReturnValue(new Promise(() => {}));

    renderPage(importUrl(FLOW_URL));
    const confirm = await screen.findByTestId("import-flow-confirm");
    fireEvent.click(confirm);
    fireEvent.click(confirm);

    expect(mockAddFlow).toHaveBeenCalledTimes(1);
  });

  it("allows another attempt when the flow can't be created", async () => {
    mockFetch(JSON.stringify(FLOW));
    mockAddFlow.mockRejectedValue(new Error("Name must be unique"));

    renderPage(importUrl(FLOW_URL));
    const confirm = await screen.findByTestId("import-flow-confirm");
    fireEvent.click(confirm);

    await waitFor(() => expect(confirm).toBeEnabled());
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it("keeps the confirmation disabled until the projects are loaded", async () => {
    mockFoldersFetched = false;
    mockFetch(JSON.stringify(FLOW));

    renderPage(importUrl(FLOW_URL));

    expect(await screen.findByTestId("import-flow-confirm")).toBeDisabled();
  });

  it.each([
    ["an untrusted origin", importUrl("https://evil.example/flow.json")],
    ["a plain HTTP address", importUrl("http://docs.langflow.org/flow.json")],
    ["a local address", importUrl("http://localhost:7860/api/v1/flows/")],
    ["a link without a URL", ""],
  ])("never requests %s", (_label, search) => {
    const fetchMock = mockFetch(JSON.stringify(FLOW));

    renderPage(search);

    expect(screen.getByTestId("import-flow-error")).toBeInTheDocument();
    expect(screen.queryByTestId("import-flow-confirm")).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("refuses a file that isn't a flow", async () => {
    mockFetch(JSON.stringify({ hello: "world" }));

    renderPage(importUrl(FLOW_URL));

    expect(await screen.findByTestId("import-flow-error")).toHaveTextContent(
      "isn't a Langflow flow",
    );
    expect(screen.queryByTestId("import-flow-confirm")).not.toBeInTheDocument();
  });

  it("offers a retry when the download fails, and recovers", async () => {
    mockFetch("", false);

    renderPage(importUrl(FLOW_URL));
    const retry = await screen.findByTestId("import-flow-retry");
    mockFetch(JSON.stringify(FLOW));
    fireEvent.click(retry);

    expect(await screen.findByTestId("import-flow-confirm")).toBeEnabled();
  });

  it("returns to the flows list on cancel without importing", async () => {
    mockFetch(JSON.stringify(FLOW));

    renderPage(importUrl(FLOW_URL));
    await screen.findByTestId("import-flow-confirm");
    fireEvent.click(screen.getByTestId("import-flow-cancel"));

    expect(mockNavigate).toHaveBeenCalledWith("/flows", { replace: true });
    expect(mockAddFlow).not.toHaveBeenCalled();
  });
});
