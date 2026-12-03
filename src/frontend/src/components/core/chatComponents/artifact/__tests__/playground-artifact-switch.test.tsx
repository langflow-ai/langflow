import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { getPlaygroundArtifactQueryKey } from "@/controllers/API/queries/artifacts";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import { PlaygroundArtifactPanel } from "../playground-artifact-panel";

/**
 * Switching the open artifact changes the version query's key inside the one
 * mounted hook the panel uses, so the previous *artifact's* body is eligible as
 * placeholder data. Against a real cache and a mock transport: what the panel
 * shows in that gap, and that stepping versions inside one artifact still keeps
 * its body on screen.
 */

const mockGet = jest.fn();

jest.mock("@/controllers/API/api", () => ({
  api: { get: (...args: unknown[]) => mockGet(...args) },
}));
jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: jest.fn(() => "/api/v1/artifacts"),
}));
jest.mock("@/controllers/API/queries/file-management", () => ({
  usePostUploadFileV2: () => ({ mutateAsync: jest.fn() }),
}));
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  // biome-ignore lint/suspicious/noExplicitAny: test selector stub
  default: (selector: any) => selector({ isBuilding: false }),
}));
jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => (
    <span data-testid={`icon-${name}`} />
  ),
}));
jest.mock("@/components/core/codeTabsComponent", () => ({
  __esModule: true,
  default: ({ code }: { code: string }) => <pre>{code}</pre>,
}));

const TITLES: Record<string, string> = {
  "art-1": "Sales report",
  "art-2": "Payroll report",
};

const card = (id: string, version = 1): PlaygroundArtifactContent => ({
  type: "artifact",
  artifact_id: id,
  artifact_key: id,
  version,
  kind: "html",
  title: TITLES[id],
  size_bytes: 12,
});

/** `ArtifactDetail` as the backend ships it: version list, newest first. */
const detail = (id: string, latest = 1) => ({
  id,
  key: id,
  title: TITLES[id],
  kind: "html",
  latest_version: latest,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  versions: Array.from({ length: latest }, (_, index) => ({
    version: latest - index,
    size_bytes: 10,
    created_at: "2026-01-01T00:00:00Z",
  })),
});

const content = (id: string, version: number) => ({
  artifact_id: id,
  version,
  kind: "html",
  title: TITLES[id],
  content: `<p>body of ${id} v${version}</p>`,
  size_bytes: 20,
  created_at: "2026-01-01T00:00:00Z",
});

/** Versions published per artifact; both have one unless a test says otherwise. */
let published: Record<string, number> = { "art-1": 1, "art-2": 1 };

const serve = (url: string) => {
  const detailMatch = /\/artifacts\/(art-\d)$/.exec(url);
  if (detailMatch) {
    const id = detailMatch[1];
    return { data: detail(id, published[id]) };
  }
  const versionMatch = /\/artifacts\/(art-\d)\/versions\/(\d+)$/.exec(url);
  if (versionMatch) {
    return { data: content(versionMatch[1], Number(versionMatch[2])) };
  }
  throw new Error(`unexpected request: ${url}`);
};

const frameSrcdoc = () =>
  screen.getByTestId("playground-artifact-frame").getAttribute("srcdoc") ?? "";

const renderPanel = () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <PlaygroundArtifactPanel />
    </QueryClientProvider>,
  );
  return client;
};

/** The slow-network switch: version bodies stay in flight, details resolve. */
const holdVersionRequests = () =>
  mockGet.mockImplementation((url: string) =>
    /versions\//.test(url)
      ? new Promise(() => {})
      : Promise.resolve(serve(url)),
  );

describe("switching the open artifact while the next body is in flight", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    published = { "art-1": 1, "art-2": 1 };
    mockGet.mockImplementation((url: string) => Promise.resolve(serve(url)));
    usePlaygroundStore.getState().closeArtifact();
  });

  it("shows a loading state instead of the previous artifact's body", async () => {
    act(() => usePlaygroundStore.getState().setOpenArtifact(card("art-1")));
    const client = renderPanel();
    await waitFor(() => expect(frameSrcdoc()).toContain("body of art-1"));

    // art-2's detail is already cached (viewed earlier this session, or a
    // re-run invalidated and refilled it), but its body is not.
    client.setQueryData(
      getPlaygroundArtifactQueryKey("art-2"),
      detail("art-2"),
    );
    holdVersionRequests();

    act(() => usePlaygroundStore.getState().setOpenArtifact(card("art-2")));

    expect(
      screen.getByTestId("playground-artifact-skeleton"),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId("playground-artifact-frame"),
    ).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("body of art-1");
  });

  it("never labels the panel with the previous artifact's title", async () => {
    act(() => usePlaygroundStore.getState().setOpenArtifact(card("art-1")));
    const client = renderPanel();
    await waitFor(() => expect(frameSrcdoc()).toContain("body of art-1"));

    client.setQueryData(
      getPlaygroundArtifactQueryKey("art-2"),
      detail("art-2"),
    );
    holdVersionRequests();

    act(() => usePlaygroundStore.getState().setOpenArtifact(card("art-2")));

    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
      "Payroll report",
    );
    expect(screen.queryByText("Sales report")).not.toBeInTheDocument();
  });

  it("renders the new artifact's own body once it arrives", async () => {
    act(() => usePlaygroundStore.getState().setOpenArtifact(card("art-1")));
    renderPanel();
    await waitFor(() => expect(frameSrcdoc()).toContain("body of art-1"));

    act(() => usePlaygroundStore.getState().setOpenArtifact(card("art-2")));

    await waitFor(() => expect(frameSrcdoc()).toContain("body of art-2"));
    expect(frameSrcdoc()).not.toContain("body of art-1");
  });

  it("keeps the current body on screen while stepping versions of one artifact", async () => {
    published["art-1"] = 2;
    act(() => usePlaygroundStore.getState().setOpenArtifact(card("art-1", 1)));
    renderPanel();
    await waitFor(() => expect(frameSrcdoc()).toContain("body of art-1 v1"));

    holdVersionRequests();
    fireEvent.click(screen.getByRole("button", { name: "Next version" }));

    // The skeleton flash the placeholder exists to prevent.
    expect(
      screen.queryByTestId("playground-artifact-skeleton"),
    ).not.toBeInTheDocument();
    expect(frameSrcdoc()).toContain("body of art-1 v1");
  });
});
