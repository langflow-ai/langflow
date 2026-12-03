import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import { PlaygroundArtifactCard } from "../playground-artifact-card";
import { PlaygroundArtifactPanel } from "../playground-artifact-panel";

/**
 * Panel + card against a real react-query cache and a mock transport, so the
 * cache behaves like a cache. The stubbed-hook suite cannot see a stale cached
 * version list at all, which is how "v2 of 1" reached QA.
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

const artifact = (version: number): PlaygroundArtifactContent => ({
  type: "artifact",
  artifact_id: "art-1",
  artifact_key: "sales-report",
  version,
  kind: "html",
  title: "Sales report",
  size_bytes: 12,
});

/** `ArtifactDetail` as the backend ships it: version list, newest first. */
const detail = (latest: number) => ({
  id: "art-1",
  key: "sales-report",
  title: "Sales report",
  kind: "html",
  latest_version: latest,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
  versions: Array.from({ length: latest }, (_, index) => ({
    version: latest - index,
    size_bytes: 10,
    created_at: "2026-01-01T00:00:00Z",
  })),
});

const versionContent = (version: number) => ({
  artifact_id: "art-1",
  version,
  kind: "html",
  title: "Sales report",
  content: `<p>body v${version}</p>`,
  size_bytes: 20,
  created_at: "2026-01-01T00:00:00Z",
});

/** Versions the server has published so far; a re-run raises it. */
let publishedVersions = 1;
/** Resolves the next version-content request, to test the stepping state. */
let releaseVersionRequest: (() => void) | null = null;

const serve = (url: string) => {
  if (url === "/api/v1/artifacts/art-1")
    return { data: detail(publishedVersions) };
  const match = /\/versions\/(\d+)$/.exec(url);
  if (match) return { data: versionContent(Number(match[1])) };
  throw new Error(`unexpected request: ${url}`);
};

const Transcript = ({ cardVersions }: { cardVersions: number[] }) => (
  <>
    {cardVersions.map((version) => (
      <PlaygroundArtifactCard key={version} content={artifact(version)} />
    ))}
    <PlaygroundArtifactPanel />
  </>
);

const renderTranscript = (cardVersions: number[]) => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <Transcript cardVersions={cardVersions} />
    </QueryClientProvider>,
  );
  return {
    ...view,
    /** The transcript as it looks after the re-run streamed its new card. */
    rerenderWith: (next: number[]) =>
      view.rerender(
        <QueryClientProvider client={client}>
          <Transcript cardVersions={next} />
        </QueryClientProvider>,
      ),
  };
};

const label = () => screen.getByTestId("playground-artifact-version-label");

describe("artifact panel against a real query cache", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    publishedVersions = 1;
    releaseVersionRequest = null;
    mockGet.mockImplementation((url: string) => Promise.resolve(serve(url)));
    usePlaygroundStore.getState().closeArtifact();
  });

  it("picks up a version published while the panel is open", async () => {
    act(() => usePlaygroundStore.getState().setOpenArtifact(artifact(1)));

    const { rerenderWith } = renderTranscript([1]);
    await waitFor(() => expect(label()).toHaveTextContent("v1 of 1"));

    // The re-run publishes v2, streams a card for it, and opens the panel at
    // that version — exactly the sequence that produced "v2 of 1".
    publishedVersions = 2;
    rerenderWith([1, 2]);
    act(() => usePlaygroundStore.getState().setOpenArtifact(artifact(2)));

    await waitFor(() => expect(label()).toHaveTextContent("v2 of 2"));
    expect(
      screen.getByRole("button", { name: "Previous version" }),
    ).not.toBeDisabled();
  });

  it("leaves v2 reachable after stepping back to v1", async () => {
    act(() => usePlaygroundStore.getState().setOpenArtifact(artifact(1)));

    const { rerenderWith } = renderTranscript([1]);
    await waitFor(() => expect(label()).toHaveTextContent("v1 of 1"));

    publishedVersions = 2;
    rerenderWith([1, 2]);
    act(() => usePlaygroundStore.getState().setOpenArtifact(artifact(2)));
    await waitFor(() => expect(label()).toHaveTextContent("v2 of 2"));

    fireEvent.click(screen.getByRole("button", { name: "Previous version" }));

    expect(label()).toHaveTextContent("v1 of 2");
    // The trap QA hit: both arrows dead on v1, with v2 unreachable.
    expect(
      screen.getByRole("button", { name: "Next version" }),
    ).not.toBeDisabled();
  });

  it("does not refetch the detail for a card the cached list already covers", async () => {
    publishedVersions = 2;
    act(() => usePlaygroundStore.getState().setOpenArtifact(artifact(2)));

    const { rerenderWith } = renderTranscript([1, 2]);
    await waitFor(() => expect(label()).toHaveTextContent("v2 of 2"));

    const detailCalls = () =>
      mockGet.mock.calls.filter((call) => call[0] === "/api/v1/artifacts/art-1")
        .length;
    const before = detailCalls();

    rerenderWith([1, 2]);

    await waitFor(() => expect(label()).toHaveTextContent("v2 of 2"));
    expect(detailCalls()).toBe(before);
  });

  it("asks for nothing for a card whose artifact does not exist yet", async () => {
    // The producing tool streams the reference before the artifact is written,
    // so the card carries no id for a moment.
    render(
      <QueryClientProvider client={new QueryClient()}>
        <PlaygroundArtifactCard content={{ ...artifact(1), artifact_id: "" }} />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByText("Sales report")).toBeVisible());
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("keeps the loaded version on screen while the next one loads", async () => {
    publishedVersions = 2;
    act(() => usePlaygroundStore.getState().setOpenArtifact(artifact(1)));

    renderTranscript([1, 2]);
    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-frame")).toHaveAttribute(
        "srcdoc",
        expect.stringContaining("body v1"),
      ),
    );

    // v2's content is held in flight: this is the slow-network step.
    mockGet.mockImplementation(
      (url: string) =>
        new Promise((resolve) => {
          releaseVersionRequest = () => resolve(serve(url));
        }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Next version" }));

    expect(
      screen.queryByTestId("playground-artifact-skeleton"),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("playground-artifact-frame")).toHaveAttribute(
      "srcdoc",
      expect.stringContaining("body v1"),
    );

    await act(async () => {
      releaseVersionRequest?.();
    });
    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-frame")).toHaveAttribute(
        "srcdoc",
        expect.stringContaining("body v2"),
      ),
    );
  });
});
