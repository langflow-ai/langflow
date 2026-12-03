import { fireEvent, render, screen } from "@testing-library/react";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import type {
  PlaygroundArtifactMetadata,
  PlaygroundArtifactVersion,
} from "../playground-artifact.types";
import { PlaygroundArtifactPanel } from "../playground-artifact-panel";

interface QueryStub<T> {
  data: T | undefined;
  isLoading: boolean;
  error: unknown;
}

/** `ArtifactDetail`: metadata plus the complete version list, newest first. */
const metadata = (total: number): QueryStub<PlaygroundArtifactMetadata> => ({
  data: {
    id: "art-1",
    key: "sales-report",
    title: "Sales report",
    kind: "html",
    latest_version: total,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-02T00:00:00Z",
    versions: Array.from({ length: total }, (_, index) => ({
      version: total - index,
      size_bytes: 10,
      created_at: "2026-01-01T00:00:00Z",
    })),
  },
  isLoading: false,
  error: null,
});

const versionContent = (
  content: string,
  overrides: Partial<PlaygroundArtifactVersion> = {},
): QueryStub<PlaygroundArtifactVersion> => ({
  data: {
    artifact_id: "art-1",
    version: 2,
    kind: "html",
    title: "Sales report",
    content,
    size_bytes: content.length,
    created_at: "2026-01-01T00:00:00Z",
    ...overrides,
  },
  isLoading: false,
  error: null,
});

const httpError = (status: number) => ({
  data: undefined,
  isLoading: false,
  error: { response: { status } },
});

let metadataQuery: QueryStub<PlaygroundArtifactMetadata> = metadata(3);
let contentQuery: QueryStub<PlaygroundArtifactVersion> =
  versionContent("<p>x</p>");
const versionCalls: { artifactId: string; version: number }[] = [];

jest.mock("@/controllers/API/queries/artifacts", () => ({
  useGetPlaygroundArtifact: () => metadataQuery,
  useGetPlaygroundArtifactVersion: (params: {
    artifactId: string;
    version: number;
  }) => {
    versionCalls.push(params);
    return contentQuery;
  },
}));
jest.mock("@/controllers/API/queries/file-management", () => ({
  usePostUploadFileV2: () => ({ mutateAsync: jest.fn() }),
}));
jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => (
    <span data-testid={`icon-${name}`} />
  ),
}));
jest.mock("@/components/core/codeTabsComponent", () => ({
  __esModule: true,
  default: ({ code, language }: { code: string; language: string }) => (
    <pre data-testid="code-viewer" data-language={language}>
      {code}
    </pre>
  ),
}));
jest.mock("@/components/core/sanitizedMarkdown", () => ({
  SanitizedMarkdown: ({ chatMessage }: { chatMessage: string }) => (
    <div data-testid="sanitized-markdown">{chatMessage}</div>
  ),
}));

const artifact = (
  props: Partial<PlaygroundArtifactContent> = {},
): PlaygroundArtifactContent => ({
  type: "artifact",
  artifact_id: "art-1",
  artifact_key: "sales-report",
  version: 2,
  kind: "html",
  title: "Sales report",
  size_bytes: 12,
  ...props,
});

const openPanel = (props: Partial<PlaygroundArtifactContent> = {}) => {
  usePlaygroundStore.getState().setOpenArtifact(artifact(props));
};

/** The card the panel must hand focus back to. */
const renderWithCard = () =>
  render(
    <>
      <button type="button" data-playground-artifact-card="art-1">
        card
      </button>
      <PlaygroundArtifactPanel />
    </>,
  );

describe("PlaygroundArtifactPanel", () => {
  beforeEach(() => {
    metadataQuery = metadata(3);
    contentQuery = versionContent("<p>x</p>");
    versionCalls.length = 0;
    usePlaygroundStore.getState().closeArtifact();
  });

  it("renders nothing while no artifact is open", () => {
    render(<PlaygroundArtifactPanel />);

    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();
  });

  it("shows a skeleton while the version loads", () => {
    metadataQuery = { data: undefined, isLoading: true, error: null };
    openPanel();

    render(<PlaygroundArtifactPanel />);

    expect(
      screen.getByTestId("playground-artifact-skeleton"),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId("playground-artifact-frame"),
    ).not.toBeInTheDocument();
  });

  it("keeps its own close button when it is docked in a column", () => {
    openPanel();

    render(<PlaygroundArtifactPanel />);

    expect(screen.getByTestId("playground-artifact-close")).toBeInTheDocument();
  });

  it("drops its close button when the surrounding modal draws one", () => {
    openPanel();

    render(<PlaygroundArtifactPanel hideClose />);

    expect(
      screen.queryByTestId("playground-artifact-close"),
    ).not.toBeInTheDocument();
    // Only the close goes: the stepper is still the panel's to draw.
    expect(screen.getByLabelText("Previous version")).toBeInTheDocument();
  });

  it("explains a 404 instead of showing an empty panel", () => {
    metadataQuery = httpError(404);
    contentQuery = httpError(404);
    openPanel();

    render(<PlaygroundArtifactPanel />);

    expect(screen.getByRole("alert")).toHaveTextContent(
      "This artifact isn't available. It was deleted, or it belongs to another account.",
    );
  });

  it("asks the user to sign in again on a 401", () => {
    contentQuery = httpError(401);
    openPanel();

    render(<PlaygroundArtifactPanel />);

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Sign in again to view this artifact.",
    );
  });

  it("renders html in a sandboxed frame carrying the CSP as the first head child", () => {
    contentQuery = versionContent(
      "<html><head></head><body>chart</body></html>",
    );
    openPanel();

    render(<PlaygroundArtifactPanel />);

    const frame = screen.getByTestId("playground-artifact-frame");
    expect(frame).toHaveAttribute("sandbox", "allow-scripts");
    const srcDoc = frame.getAttribute("srcdoc") ?? "";
    expect(srcDoc).toMatch(
      /<head><meta http-equiv="Content-Security-Policy" content="default-src 'none'/,
    );
    expect(srcDoc).not.toContain("allow-same-origin");
  });

  it("labels the stepper with the version and the total", () => {
    openPanel();

    render(<PlaygroundArtifactPanel />);

    expect(
      screen.getByTestId("playground-artifact-version-label"),
    ).toHaveTextContent("v2 of 3");
  });

  it("fetches the next version when the stepper advances", () => {
    openPanel();

    render(<PlaygroundArtifactPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Next version" }));

    expect(versionCalls.at(-1)).toEqual({ artifactId: "art-1", version: 3 });
    expect(
      screen.getByTestId("playground-artifact-version-label"),
    ).toHaveTextContent("v3 of 3");
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled();
  });

  it("disables the back step on the first version", () => {
    openPanel({ version: 1 });

    render(<PlaygroundArtifactPanel />);

    expect(
      screen.getByRole("button", { name: "Previous version" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Next version" }),
    ).not.toBeDisabled();
  });

  it("counts the total from the version list the detail response carries", () => {
    metadataQuery = metadata(4);
    openPanel({ version: 2 });

    render(<PlaygroundArtifactPanel />);

    expect(
      screen.getByTestId("playground-artifact-version-label"),
    ).toHaveTextContent("v2 of 4");
  });

  // The card's own version is not necessarily the latest, so claiming it as
  // the total states a wrong one ("v3 of 3" for v3 of 5) and hides Next.
  it("states no total before the version list arrives", () => {
    metadataQuery = { data: undefined, isLoading: true, error: null };
    openPanel({ version: 3 });

    render(<PlaygroundArtifactPanel />);

    const label = screen.getByTestId("playground-artifact-version-label");
    expect(label).toHaveTextContent("Version 3");
    expect(label.textContent ?? "").not.toMatch(/of \d/);
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Previous version" }),
    ).not.toBeDisabled();
  });

  it("states the total as soon as the version list arrives", () => {
    metadataQuery = metadata(5);
    openPanel({ version: 3 });

    render(<PlaygroundArtifactPanel />);

    expect(
      screen.getByTestId("playground-artifact-version-label"),
    ).toHaveTextContent("v3 of 5");
    expect(
      screen.getByRole("button", { name: "Next version" }),
    ).not.toBeDisabled();
  });

  it("keeps Next disabled while the version list is missing", () => {
    // No total is known, so there is no version to step to. The card's own
    // version must not stand in for the total: the user may already have
    // stepped past it, and a stepper enabled on a guess goes nowhere.
    metadataQuery = { data: undefined, isLoading: false, error: null };
    openPanel({ version: 2 });
    usePlaygroundStore.getState().setOpenArtifactVersion(4);

    render(<PlaygroundArtifactPanel />);
    const next = screen.getByRole("button", { name: "Next version" });
    expect(next).toBeDisabled();

    fireEvent.click(next);

    expect(usePlaygroundStore.getState().openArtifactVersion).toBe(4);
    expect(versionCalls.at(-1)).toEqual({ artifactId: "art-1", version: 4 });
  });

  it("keeps the stepper readable with 50 versions", () => {
    metadataQuery = metadata(50);
    openPanel({ version: 1 });

    render(<PlaygroundArtifactPanel />);

    expect(
      screen.getByTestId("playground-artifact-version-label"),
    ).toHaveTextContent("v1 of 50");
    expect(screen.getByTestId("playground-artifact-version-label")).toHaveClass(
      "whitespace-nowrap",
    );
  });

  it("closes on the close button and returns focus to the card", () => {
    openPanel();

    renderWithCard();
    fireEvent.click(screen.getByTestId("playground-artifact-close"));

    expect(usePlaygroundStore.getState().openArtifact).toBeNull();
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "card" }),
    );
  });

  it("closes on Escape and returns focus to the card", () => {
    openPanel();

    renderWithCard();
    fireEvent.keyDown(document, { key: "Escape" });

    expect(usePlaygroundStore.getState().openArtifact).toBeNull();
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "card" }),
    );
  });

  it("keeps a long unbroken title inside the header", () => {
    const title = `report_${"y".repeat(300)}`;
    contentQuery = versionContent("<p>x</p>", { title });
    openPanel({ title });

    render(<PlaygroundArtifactPanel />);

    const heading = screen.getByRole("heading", { level: 2 });
    expect(heading).toHaveClass("truncate", "min-w-0");
    expect(heading).toHaveAttribute("title", title);
  });

  it("fills its column instead of shrink-wrapping to the header", () => {
    openPanel();

    render(<PlaygroundArtifactPanel />);

    // As a flex item with no grow, the panel takes the width of this header's
    // own content (~300px) and leaves the rest of its column blank — which is
    // also what held the preview frame under every 480px media query.
    const section = screen.getByTestId("playground-artifact-panel");
    expect(section).toHaveClass("flex-1", "min-w-0");
  });

  it("does not pass the backend's null language to the code viewer", () => {
    // ArtifactVersionContent.language is Optional[str], so an html artifact
    // arrives with language: null.
    contentQuery = versionContent("<p>x</p>", { language: null });
    openPanel();

    render(<PlaygroundArtifactPanel />);
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Code" }));

    const viewer = screen.getByTestId("code-viewer");
    expect(viewer).toHaveAttribute("data-language", "html");
    expect(viewer.getAttribute("data-language")).not.toBe("null");
  });

  it("shows the code view through the app's code viewer", () => {
    contentQuery = versionContent("print('hi')", {
      kind: "code",
      language: "python",
    });
    openPanel({ kind: "code", language: "python" });

    render(<PlaygroundArtifactPanel />);
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Code" }));

    // Radix unmounts the Preview panel on switch, so the one viewer on screen
    // is the Code tab's.
    expect(screen.getByTestId("code-viewer")).toHaveAttribute(
      "data-language",
      "python",
    );
  });

  // QA gap-fill: the in-between state. Nothing the viewer can press may appear
  // before the content has arrived, otherwise Copy / Download / Save to Files
  // act on a version that is not on screen yet.
  it("offers no actions while the version is still loading", () => {
    contentQuery = { data: undefined, isLoading: true, error: null };
    openPanel();

    render(<PlaygroundArtifactPanel />);

    expect(
      screen.getByTestId("playground-artifact-skeleton"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Download" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Save to Files" })).toBeNull();
    expect(screen.queryByRole("tab")).toBeNull();
  });

  it("offers no actions when the artifact is gone", () => {
    metadataQuery = httpError(404);
    contentQuery = httpError(404);
    openPanel();

    render(<PlaygroundArtifactPanel />);

    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Download" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Save to Files" })).toBeNull();
  });

  it("keeps the close control reachable while loading, so the panel is never a trap", () => {
    contentQuery = { data: undefined, isLoading: true, error: null };
    openPanel();

    renderWithCard();

    expect(screen.getByTestId("playground-artifact-close")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(usePlaygroundStore.getState().openArtifact).toBeNull();
  });
});
