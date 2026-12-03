import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { InlineArtifactBlock } from "../inline-artifact-block";

jest.mock("@/components/core/codeTabsComponent", () => ({
  __esModule: true,
  default: ({ code, language }: { code: string; language: string }) => (
    <pre data-testid="code-viewer" data-language={language}>
      {code}
    </pre>
  ),
}));

const renderBlock = (
  props: Partial<Parameters<typeof InlineArtifactBlock>[0]> = {},
) =>
  render(
    <InlineArtifactBlock
      kind="mermaid"
      language="mermaid"
      content="graph TD;A-->B"
      defaultTab="preview"
      {...props}
    />,
  );

describe("InlineArtifactBlock", () => {
  it("should render the frame under the artifact CSP with scripts only", () => {
    renderBlock();

    const frame = screen.getByTestId("inline-artifact-frame");
    expect(frame).toHaveAttribute("sandbox", "allow-scripts");
    expect(frame.getAttribute("srcdoc")).toContain("default-src 'none'");
    expect(frame.getAttribute("srcdoc")).toContain("img-src data: blob:");
  });

  it("should surface mermaid's own parse error instead of a blank frame", () => {
    renderBlock({ content: "graph TD;A--" });

    const srcdoc = screen
      .getByTestId("inline-artifact-frame")
      .getAttribute("srcdoc");
    expect(srcdoc).toContain(".catch(function(error){");
    expect(srcdoc).toContain('pre.setAttribute("role","alert")');
    expect(srcdoc).toContain(
      "pre.textContent=String(error&&error.message?error.message:error)",
    );
  });

  it("should mount no frame when the block opens on its code tab", () => {
    renderBlock({
      defaultTab: "code",
      kind: "html",
      language: "html",
      content: "<h1>a</h1>",
    });

    expect(
      screen.queryByTestId("inline-artifact-frame"),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("code-viewer")).toHaveTextContent("<h1>a</h1>");
  });

  it("should show the source on the code tab, with the fence's language", async () => {
    renderBlock({ kind: "html", language: "html", content: "<h1>Report</h1>" });

    await userEvent.click(screen.getByRole("tab", { name: "Code" }));

    expect(screen.getByTestId("code-viewer")).toHaveAttribute(
      "data-language",
      "html",
    );
    expect(screen.getByTestId("code-viewer")).toHaveTextContent(
      "<h1>Report</h1>",
    );
  });

  it("should move the body into a dialog on expand, never render two frames", async () => {
    renderBlock();
    expect(screen.getAllByTestId("inline-artifact-frame")).toHaveLength(1);

    await userEvent.click(screen.getByLabelText("Expand"));

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getAllByTestId("inline-artifact-frame")).toHaveLength(1);
    // The box keeps its place in the transcript while the dialog is open.
    expect(screen.getByTestId("inline-artifact-block")).toBeInTheDocument();
    expect(screen.queryByLabelText("Expand")).not.toBeInTheDocument();
  });

  it("should give the frame its own viewport and let source size to content", async () => {
    renderBlock();

    expect(screen.getByRole("tabpanel").className).toContain("h-[22rem]");

    await userEvent.click(screen.getByRole("tab", { name: "Code" }));

    const codePanel = screen.getByRole("tabpanel");
    expect(codePanel.className).toContain("max-h-[22rem]");
    expect(codePanel.className).not.toContain(" h-[22rem]");
    expect(screen.getByTestId("inline-artifact-block").className).not.toContain(
      "h-[22rem]",
    );
  });

  it("should draw the streaming block in the same box, source only", () => {
    renderBlock({ isStreaming: true, defaultTab: "code" });

    expect(screen.getByTestId("inline-artifact-block")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Code" })).toHaveAttribute(
      "data-state",
      "active",
    );
    expect(screen.getByRole("tab", { name: "Preview" })).toBeDisabled();
    expect(screen.getByTestId("inline-artifact-expand")).toBeDisabled();
    expect(
      screen.queryByTestId("inline-artifact-frame"),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("code-viewer")).toHaveTextContent("graph TD;A--");
  });

  it("should switch to the preview in the same box when the fence closes", () => {
    const { rerender } = render(
      <InlineArtifactBlock
        kind="mermaid"
        language="mermaid"
        content="graph TD;A--"
        defaultTab="code"
        isStreaming
      />,
    );
    const streamingBox = screen.getByTestId("inline-artifact-block");

    rerender(
      <InlineArtifactBlock
        kind="mermaid"
        language="mermaid"
        content="graph TD;A-->B"
        defaultTab="preview"
        isStreaming={false}
      />,
    );

    // Same element, not a replacement: that is what keeps it from reading as a
    // layout jump.
    expect(screen.getByTestId("inline-artifact-block")).toBe(streamingBox);
    expect(screen.getByRole("tab", { name: "Preview" })).toHaveAttribute(
      "data-state",
      "active",
    );
    expect(screen.getByRole("tab", { name: "Preview" })).not.toBeDisabled();
    expect(screen.getByTestId("inline-artifact-frame")).toBeInTheDocument();
  });

  it("should keep a reader's Code choice on a finished block", async () => {
    renderBlock();

    await userEvent.click(screen.getByRole("tab", { name: "Code" }));

    expect(screen.getByRole("tab", { name: "Code" })).toHaveAttribute(
      "data-state",
      "active",
    );
    expect(
      screen.queryByTestId("inline-artifact-frame"),
    ).not.toBeInTheDocument();
  });

  it("should keep a 200k-character unbroken body inside the box", () => {
    renderBlock({ content: `graph TD;A[${"x".repeat(200_000)}]-->B` });

    expect(screen.getByTestId("inline-artifact-block").className).toContain(
      "min-w-0",
    );
    expect(screen.getByRole("tabpanel").className).toContain("h-[22rem]");
    expect(
      screen.getByTestId("inline-artifact-frame").getAttribute("srcdoc"),
    ).toContain("x".repeat(200_000));
  });
});
