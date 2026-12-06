import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import type { FlowType } from "@/types/flow";
import { PlaygroundArtifactCard } from "../playground-artifact-card";
import { PlaygroundArtifactPanel } from "../playground-artifact-panel";

/**
 * Which artifact the transcript opens by itself. Only a card the build stream
 * delivered may open the panel: stored history is history, however many runs
 * follow and whether or not one is in flight while it mounts. Asserted on what
 * the panel renders, against a real query cache and a mock transport.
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

/** The run in flight, read live by the card on every render. */
let isBuilding = false;
jest.mock("@/stores/flowStore", () => {
  // biome-ignore lint/suspicious/noExplicitAny: test selector stub
  const store: any = (selector: any) => selector({ isBuilding });
  store.getState = () => ({ resetFlow: () => {} });
  return { __esModule: true, default: store };
});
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

/** A card in the transcript, written as the artifact id and its version. */
type CardRef = [artifactId: string, version: number];

const card = ([id, version]: CardRef): PlaygroundArtifactContent => ({
  type: "artifact",
  artifact_id: id,
  artifact_key: id,
  version,
  kind: "html",
  title: TITLES[id],
  size_bytes: 12,
});

/** What the build stream delivered: the card for this version is new. */
const stream = ([id, version]: CardRef) =>
  usePlaygroundStore.getState().markArtifactStreamed(id, version);

const openFlow = { id: "flow-1", name: "Reports" } as FlowType;
const otherFlow = { id: "flow-2", name: "Payroll" } as FlowType;

/** Versions published per artifact; a re-run raises the count. */
let published: Record<string, number> = { "art-1": 1, "art-2": 1 };

const serve = (url: string) => {
  const detailMatch = /\/artifacts\/(art-\d)$/.exec(url);
  if (detailMatch) {
    const id = detailMatch[1];
    const latest = published[id];
    return {
      data: {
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
      },
    };
  }
  const versionMatch = /\/artifacts\/(art-\d)\/versions\/(\d+)$/.exec(url);
  if (versionMatch) {
    const [, id, version] = versionMatch;
    return {
      data: {
        artifact_id: id,
        version: Number(version),
        kind: "html",
        title: TITLES[id],
        content: `<p>body of ${id} v${version}</p>`,
        size_bytes: 20,
        created_at: "2026-01-01T00:00:00Z",
      },
    };
  }
  throw new Error(`unexpected request: ${url}`);
};

const Transcript = ({ cards }: { cards: CardRef[] }) => (
  <>
    {cards.map(([id, version]) => (
      <PlaygroundArtifactCard
        key={`${id}-${version}`}
        content={card([id, version])}
      />
    ))}
    <PlaygroundArtifactPanel />
  </>
);

const renderTranscript = (cards: CardRef[]) => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <Transcript cards={cards} />
    </QueryClientProvider>,
  );
  return {
    ...view,
    /** The transcript after the next run streamed its cards. */
    rerenderWith: (next: CardRef[]) =>
      view.rerender(
        <QueryClientProvider client={client}>
          <Transcript cards={next} />
        </QueryClientProvider>,
      ),
  };
};

describe("the artifact the transcript opens by itself", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    isBuilding = false;
    published = { "art-1": 1, "art-2": 1 };
    mockGet.mockImplementation((url: string) => Promise.resolve(serve(url)));
    // The flow whose Playground the transcript belongs to.
    useFlowsManagerStore.getState().setCurrentFlow(openFlow);
    // Clears the open panel and everything the stream recorded.
    usePlaygroundStore.getState().reset();
  });

  it("opens nothing when a stored transcript renders", async () => {
    renderTranscript([
      ["art-1", 1],
      ["art-2", 1],
    ]);

    await waitFor(() =>
      expect(screen.getAllByTestId("playground-artifact-card")).toHaveLength(2),
    );
    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();
  });

  it("opens the card the live run produced at its own version", async () => {
    const { rerenderWith } = renderTranscript([["art-1", 1]]);
    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-card")).toBeVisible(),
    );

    // The re-run publishes v2 and streams a card for it.
    isBuilding = true;
    published["art-1"] = 2;
    stream(["art-1", 2]);
    rerenderWith([
      ["art-1", 1],
      ["art-1", 2],
    ]);

    await waitFor(() =>
      expect(
        screen.getByTestId("playground-artifact-version-label"),
      ).toHaveTextContent("v2 of 2"),
    );
    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-frame")).toHaveAttribute(
        "srcdoc",
        expect.stringContaining("body of art-1 v2"),
      ),
    );
  });

  it("keeps historical cards shut when a later run starts", async () => {
    const { rerenderWith } = renderTranscript([
      ["art-1", 1],
      ["art-2", 1],
    ]);
    await waitFor(() =>
      expect(screen.getAllByTestId("playground-artifact-card")).toHaveLength(2),
    );

    // The run has started but has produced nothing yet: the cards on screen
    // are all history, and none of them may claim the panel.
    isBuilding = true;
    rerenderWith([
      ["art-1", 1],
      ["art-2", 1],
    ]);

    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();
    expect(usePlaygroundStore.getState().openArtifact).toBeNull();
  });

  it("opens nothing when the whole stored transcript mounts during a run", async () => {
    // The Playground was closed during a slow run and reopened before the run
    // emitted anything: every card mounts mid-run, and all of them are
    // history. A rule based on "mounted while a run was in flight" let the
    // last card claim the panel here.
    isBuilding = true;
    renderTranscript([
      ["art-1", 1],
      ["art-2", 1],
    ]);

    await waitFor(() =>
      expect(screen.getAllByTestId("playground-artifact-card")).toHaveLength(2),
    );
    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();
    expect(usePlaygroundStore.getState().openArtifact).toBeNull();
  });

  it("opens the streamed card when it is not the last one in the transcript", async () => {
    // The run publishes v2 of the first artifact, which lands above the newer
    // Payroll card: the streamed card is not the last one on screen.
    const { rerenderWith } = renderTranscript([
      ["art-1", 1],
      ["art-2", 1],
    ]);
    await waitFor(() =>
      expect(screen.getAllByTestId("playground-artifact-card")).toHaveLength(2),
    );

    published["art-1"] = 2;
    stream(["art-1", 2]);
    rerenderWith([
      ["art-1", 1],
      ["art-1", 2],
      ["art-2", 1],
    ]);

    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
        "Sales report",
      ),
    );
    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-frame")).toHaveAttribute(
        "srcdoc",
        expect.stringContaining("body of art-1 v2"),
      ),
    );
  });

  it("opens a card a run too fast to still be building streamed in", async () => {
    // A trivial flow finishes before its card paints, so no run is in flight
    // by the time the card mounts. It is still the artifact the run produced.
    const { rerenderWith } = renderTranscript([["art-1", 1]]);
    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-card")).toBeVisible(),
    );

    stream(["art-2", 1]);
    rerenderWith([
      ["art-1", 1],
      ["art-2", 1],
    ]);

    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
        "Payroll report",
      ),
    );
    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-frame")).toHaveAttribute(
        "srcdoc",
        expect.stringContaining("body of art-2 v1"),
      ),
    );
  });

  it("does not reopen a card that already claimed the panel when the transcript remounts", async () => {
    stream(["art-2", 1]);
    const first = renderTranscript([
      ["art-1", 1],
      ["art-2", 1],
    ]);
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
        "Payroll report",
      ),
    );

    usePlaygroundStore.getState().closeArtifact();
    first.unmount();

    // The Playground is reopened on the same transcript while a later run is
    // in flight. The artifact was already shown once and must stay shut.
    isBuilding = true;
    renderTranscript([
      ["art-1", 1],
      ["art-2", 1],
    ]);

    await waitFor(() =>
      expect(screen.getAllByTestId("playground-artifact-card")).toHaveLength(2),
    );
    expect(usePlaygroundStore.getState().openArtifact).toBeNull();
  });

  it("opens nothing after leaving the flow and coming back to it", async () => {
    // The run streamed a card, the Playground was closed, and the person left
    // the flow without reloading. Coming back, the card for that version is
    // read out of stored history, so it must open nothing — even though it
    // names the same artifact and version the run produced.
    stream(["art-1", 1]);
    useFlowsManagerStore.getState().setCurrentFlow(undefined);
    useFlowsManagerStore.getState().setCurrentFlow(openFlow);

    renderTranscript([["art-1", 1]]);

    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-card")).toBeVisible(),
    );
    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();
    expect(usePlaygroundStore.getState().openArtifact).toBeNull();
  });

  it("opens nothing for a card of an artifact streamed in another flow", async () => {
    stream(["art-1", 1]);
    useFlowsManagerStore.getState().setCurrentFlow(otherFlow);

    renderTranscript([["art-1", 1]]);

    await waitFor(() =>
      expect(screen.getByTestId("playground-artifact-card")).toBeVisible(),
    );
    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();
  });

  it("opens a card streamed mid-run once its artifact id arrives", async () => {
    // The producing tool emits the reference before the artifact is written,
    // so the card mounts without an id and gets one while the run continues.
    isBuilding = true;
    stream(["art-1", 1]);
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const tree = (content: PlaygroundArtifactContent) => (
      <QueryClientProvider client={client}>
        <PlaygroundArtifactCard content={content} />
        <PlaygroundArtifactPanel />
      </QueryClientProvider>
    );
    const { rerender } = render(
      tree({ ...card(["art-1", 1]), artifact_id: "" }),
    );

    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();

    rerender(tree(card(["art-1", 1])));

    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
        "Sales report",
      ),
    );
  });
});
