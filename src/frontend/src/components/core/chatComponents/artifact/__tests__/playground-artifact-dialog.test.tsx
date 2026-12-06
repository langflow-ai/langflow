import { act, cleanup, render, screen } from "@testing-library/react";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import { PlaygroundArtifactDialog } from "../playground-artifact-dialog";

jest.mock("../playground-artifact-panel", () => ({
  PlaygroundArtifactPanel: ({ hideClose }: { hideClose?: boolean }) => (
    <div
      data-testid="playground-artifact-panel"
      data-hide-close={String(Boolean(hideClose))}
    />
  ),
}));

const artifact: PlaygroundArtifactContent = {
  type: "artifact",
  artifact_id: "art-1",
  artifact_key: "sales-report",
  version: 1,
  kind: "html",
  title: "Sales report",
  size_bytes: 10,
};

describe("PlaygroundArtifactDialog", () => {
  afterEach(() => {
    cleanup();
    act(() => {
      usePlaygroundStore.getState().closeArtifact();
    });
  });

  it("stays out of the DOM while no artifact is open", () => {
    render(<PlaygroundArtifactDialog />);

    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();
  });

  it("shows the viewer over the standalone playground chat", () => {
    act(() => {
      usePlaygroundStore.getState().setOpenArtifact(artifact);
    });

    render(<PlaygroundArtifactDialog />);

    expect(screen.getByTestId("playground-artifact-panel")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
  it("lets the modal own the close button, so there is only one", () => {
    act(() => {
      usePlaygroundStore.getState().setOpenArtifact(artifact);
    });

    render(<PlaygroundArtifactDialog />);

    // The dialog already draws a labelled close in the same corner; the panel
    // drawing its own put two targets a few pixels apart on one action.
    expect(screen.getByTestId("playground-artifact-panel")).toHaveAttribute(
      "data-hide-close",
      "true",
    );
    expect(screen.getAllByRole("button", { name: /close/i })).toHaveLength(1);
  });

  it("asks for a viewport height instead of shrink-wrapping the artifact", () => {
    act(() => {
      usePlaygroundStore.getState().setOpenArtifact(artifact);
    });

    render(<PlaygroundArtifactDialog />);

    // jsdom computes no layout, so the height the dialog asks for is the only
    // observable: with the `-h-full` size it asked for none and the modal
    // collapsed to ~280px around a clipped iframe.
    expect(screen.getByRole("dialog").className).toMatch(/h-\[\d+vh\]/);
  });
});
