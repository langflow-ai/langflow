import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render as rtlRender, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import { PlaygroundArtifactCard } from "../playground-artifact-card";

// The card reads the artifact query cache to keep an open panel's version list
// in step, so it needs the provider the app always gives it.
const render = (ui: ReactNode) =>
  rtlRender(
    <QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>,
  );

let isBuilding = false;
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  // biome-ignore lint/suspicious/noExplicitAny: test selector stub
  default: (selector: any) => selector({ isBuilding }),
}));
jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => (
    <span data-testid={`icon-${name}`} />
  ),
}));

const makeArtifact = (
  props: Partial<PlaygroundArtifactContent> = {},
): PlaygroundArtifactContent => ({
  type: "artifact",
  artifact_id: "art-1",
  artifact_key: "sales-report",
  version: 2,
  kind: "html",
  title: "Sales report",
  size_bytes: 2048,
  ...props,
});

describe("PlaygroundArtifactCard", () => {
  beforeEach(() => {
    isBuilding = false;
    usePlaygroundStore.getState().reset();
  });

  it("shows the kind, the title and the version", () => {
    render(<PlaygroundArtifactCard content={makeArtifact()} />);

    expect(screen.getByText("Sales report")).toBeInTheDocument();
    expect(screen.getByText(/HTML page/)).toBeInTheDocument();
    expect(screen.getByText(/Version 2/)).toBeInTheDocument();
    expect(screen.getByTestId("icon-Globe")).toBeInTheDocument();
  });

  it("opens the panel at its own version when clicked", () => {
    render(<PlaygroundArtifactCard content={makeArtifact()} />);

    fireEvent.click(screen.getByTestId("playground-artifact-card"));

    expect(usePlaygroundStore.getState().openArtifact?.artifact_id).toBe(
      "art-1",
    );
    expect(usePlaygroundStore.getState().openArtifactVersion).toBe(2);
  });

  it("shows a creating state while the producing tool is still running", () => {
    isBuilding = true;

    render(
      <PlaygroundArtifactCard
        content={makeArtifact({ artifact_id: "", size_bytes: 0 })}
      />,
    );

    expect(screen.getByText("Creating Sales report…")).toBeInTheDocument();
    expect(screen.getByTestId("playground-artifact-card")).toBeDisabled();
    expect(screen.queryByText(/Version/)).not.toBeInTheDocument();
  });

  it("never shows a creating state on a reloaded history", () => {
    isBuilding = false;

    render(
      <PlaygroundArtifactCard content={makeArtifact({ artifact_id: "" })} />,
    );

    expect(screen.queryByText(/Creating/)).not.toBeInTheDocument();
    expect(screen.getByTestId("playground-artifact-card")).not.toBeDisabled();
  });

  it("opens by itself for an artifact the run streamed in", () => {
    usePlaygroundStore.getState().markArtifactStreamed("art-1", 2);

    render(<PlaygroundArtifactCard content={makeArtifact()} />);

    expect(usePlaygroundStore.getState().openArtifact?.artifact_id).toBe(
      "art-1",
    );
  });

  it("stays closed when a stored history renders during a run", () => {
    isBuilding = true;

    render(<PlaygroundArtifactCard content={makeArtifact()} />);

    expect(usePlaygroundStore.getState().openArtifact).toBeNull();
  });

  it("keeps a 300-character unbroken title inside the card", () => {
    const title = `report_${"x".repeat(300)}`;

    render(<PlaygroundArtifactCard content={makeArtifact({ title })} />);

    const label = screen.getByText(title);
    expect(label).toHaveClass("truncate");
    expect(label).toHaveAttribute("title", title);
    // The flex child that holds the text must be shrinkable, or the card
    // grows past the chat column.
    expect(label.parentElement).toHaveClass("min-w-0");
  });

  it("labels itself for screen readers with the artifact title", () => {
    render(<PlaygroundArtifactCard content={makeArtifact()} />);

    expect(
      screen.getByRole("button", { name: "Open Sales report" }),
    ).toBeInTheDocument();
  });
});
