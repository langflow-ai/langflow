import { render, screen } from "@testing-library/react";
import { PlaygroundArtifactPreview } from "../playground-artifact-preview";

jest.mock("@/components/core/codeTabsComponent", () => ({
  __esModule: true,
  default: ({ code, language }: { code: string; language: string }) => (
    <pre data-testid="code-viewer" data-language={language}>
      {code}
    </pre>
  ),
}));
jest.mock("@/components/core/sanitizedMarkdown", () => ({
  SanitizedMarkdown: ({
    chatMessage,
    renderDocuments,
  }: {
    chatMessage: string;
    renderDocuments?: boolean;
  }) => (
    <div
      data-testid="sanitized-markdown"
      data-render-documents={String(Boolean(renderDocuments))}
    >
      {chatMessage}
    </div>
  ),
}));

describe("PlaygroundArtifactPreview", () => {
  it("renders markdown through the sanitizing renderer, never as HTML", () => {
    render(
      <PlaygroundArtifactPreview
        kind="markdown"
        title="Notes"
        content="# Title\n\n<img src=x onerror=alert(1)>"
      />,
    );

    expect(screen.getByTestId("sanitized-markdown")).toBeInTheDocument();
    expect(
      screen.queryByTestId("playground-artifact-frame"),
    ).not.toBeInTheDocument();
  });

  it("does not nest a frame inside the panel for a markdown artifact's fences", () => {
    render(
      <PlaygroundArtifactPreview
        kind="markdown"
        title="Plan"
        content={"Plan:\n\n```mermaid\ngraph TD;A-->B\n```"}
      />,
    );

    expect(screen.getByTestId("sanitized-markdown")).toHaveAttribute(
      "data-render-documents",
      "false",
    );
  });

  it("renders a code artifact through the app's code viewer", () => {
    render(
      <PlaygroundArtifactPreview
        kind="code"
        language="python"
        title="script.py"
        content="print('hi')"
      />,
    );

    expect(screen.getByTestId("code-viewer")).toHaveAttribute(
      "data-language",
      "python",
    );
  });

  it("says so when a version has no content", () => {
    render(
      <PlaygroundArtifactPreview kind="html" title="Empty" content="   " />,
    );

    expect(screen.getByText("This version is empty.")).toBeInTheDocument();
    expect(
      screen.queryByTestId("playground-artifact-frame"),
    ).not.toBeInTheDocument();
  });

  it("frames a mermaid diagram with no same-origin access", () => {
    render(
      <PlaygroundArtifactPreview
        kind="mermaid"
        title="Flow"
        content="flowchart TD\n A --> B"
      />,
    );

    const frame = screen.getByTestId("playground-artifact-frame");
    expect(frame).toHaveAttribute("sandbox", "allow-scripts");
    expect(frame).toHaveAttribute("title", "Flow");
    expect(frame.getAttribute("srcdoc")).toContain(
      "mermaid/10.9.3/mermaid.min.js",
    );
  });

  it("passes both in-frame messages to the frame as translated text", () => {
    render(
      <PlaygroundArtifactPreview
        kind="html"
        title="Report"
        content='<img src="https://placehold.co/300x100" alt="chart">'
      />,
    );

    const srcdoc =
      screen.getByTestId("playground-artifact-frame").getAttribute("srcdoc") ??
      "";
    expect(srcdoc).toContain('addEventListener("securitypolicyviolation"');
    expect(srcdoc).toContain("Artifacts can only use what they include");
    expect(srcdoc).toContain("A library this artifact needs didn't load");
  });

  it("keeps a one-line 100k-character code artifact inside its own box", () => {
    const { container } = render(
      <PlaygroundArtifactPreview
        kind="code"
        language="json"
        title="payload.json"
        content={`{"blob":"${"z".repeat(100_000)}"}`}
      />,
    );

    // The code viewer sets `white-space: pre` inline on its own <code>, so it
    // scrolls rather than wraps; the box must own that scroll and stay
    // shrinkable, or the long line pushes the panel wider than the chat.
    const box = container.firstElementChild as HTMLElement;
    expect(box.className).toContain("overflow-auto");
    expect(box.className).toContain("min-w-0");
    expect(box.className).not.toContain("whitespace-pre-wrap");
  });
});
