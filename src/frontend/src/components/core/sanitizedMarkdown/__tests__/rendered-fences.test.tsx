// jest.setup.js globally stubs react-markdown. This suite intentionally runs
// the real renderer so the fence -> frame decision is exercised end to end.
jest.unmock("react-markdown");

import { render, screen } from "@testing-library/react";
import { SanitizedMarkdown } from "../index";

jest.mock("@/components/core/codeTabsComponent", () => ({
  __esModule: true,
  default: ({ code, language }: { code: string; language: string }) => (
    <pre data-testid="code-viewer" data-language={language}>
      {code}
    </pre>
  ),
}));
jest.mock("rehype-mathjax/browser", () => () => {});
jest.mock("remark-gfm", () => () => {});

const fence = (language: string, body: string) =>
  `Here you go:\n\n\`\`\`${language}\n${body}\n\`\`\`\n`;

describe("SanitizedMarkdown rendered fences", () => {
  it("should render a mermaid fence as a frame, not as source", () => {
    render(
      <SanitizedMarkdown
        chatMessage={fence("mermaid", "graph TD;Start-->Finish")}
        isEmpty={false}
        renderDocuments
      />,
    );

    const frame = screen.getByTestId("inline-artifact-frame");
    expect(frame).toHaveAttribute("sandbox", "allow-scripts");
    expect(frame.getAttribute("srcdoc")).toContain(
      'mermaid.render("artifact-diagram","graph TD;Start-->Finish")',
    );
    expect(screen.queryByTestId("code-viewer")).not.toBeInTheDocument();
  });

  it("should render an svg fence as a frame", () => {
    render(
      <SanitizedMarkdown
        chatMessage={fence("svg", '<svg viewBox="0 0 10 10"></svg>')}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(
      screen.getByTestId("inline-artifact-frame").getAttribute("srcdoc"),
    ).toContain('<svg viewBox="0 0 10 10">');
  });

  it("should render an html fence with the code view one click away", async () => {
    render(
      <SanitizedMarkdown
        chatMessage={fence("html", "<h1>Report</h1>")}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(screen.getByTestId("inline-artifact-frame")).toBeInTheDocument();
    const code = screen.getByRole("tab", { name: "Code" });
    expect(code).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Preview" })).toHaveAttribute(
      "data-state",
      "active",
    );
  });

  it("should leave a python fence to the code viewer", () => {
    render(
      <SanitizedMarkdown
        chatMessage={fence("python", "print('hi')")}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(screen.getByTestId("code-viewer")).toHaveAttribute(
      "data-language",
      "python",
    );
    expect(
      screen.queryByTestId("inline-artifact-frame"),
    ).not.toBeInTheDocument();
  });

  it("should leave a bash fence to the code viewer", () => {
    render(
      <SanitizedMarkdown
        chatMessage={fence("bash", "echo hi")}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(screen.getByTestId("code-viewer")).toHaveAttribute(
      "data-language",
      "bash",
    );
  });

  it("should not render a fence whose closing marker has not streamed yet", () => {
    render(
      <SanitizedMarkdown
        chatMessage={"Here you go:\n\n```html\n<html><body><div"}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(
      screen.queryByTestId("inline-artifact-frame"),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("code-viewer")).toHaveAttribute(
      "data-language",
      "html",
    );
    // Same box as the finished block, with Preview not yet available.
    expect(screen.getByTestId("inline-artifact-block")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Preview" })).toBeDisabled();
  });

  it("should not wrap a streaming python fence in artifact chrome", () => {
    render(
      <SanitizedMarkdown
        chatMessage={"Here you go:\n\n```python\nprint('h"}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(
      screen.queryByTestId("inline-artifact-block"),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(screen.getByTestId("code-viewer")).toHaveAttribute(
      "data-language",
      "python",
    );
  });

  it("should render the same fence once its closing marker arrives", () => {
    const { rerender } = render(
      <SanitizedMarkdown
        chatMessage={"```mermaid\ngraph TD;A-->B"}
        isEmpty={false}
        renderDocuments
      />,
    );
    expect(
      screen.queryByTestId("inline-artifact-frame"),
    ).not.toBeInTheDocument();

    const streamingBox = screen.getByTestId("inline-artifact-block");

    rerender(
      <SanitizedMarkdown
        chatMessage={"```mermaid\ngraph TD;A-->B\n```\n"}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(screen.getByTestId("inline-artifact-frame")).toBeInTheDocument();
    // The box the source streamed into is the box the diagram lands in.
    expect(screen.getByTestId("inline-artifact-block")).toBe(streamingBox);
    expect(screen.getByRole("tab", { name: "Preview" })).toHaveAttribute(
      "data-state",
      "active",
    );
  });

  it("should print source when the call site does not opt in (editor, artifact panel)", () => {
    render(
      <SanitizedMarkdown
        chatMessage={fence("mermaid", "graph TD;A-->B")}
        isEmpty={false}
      />,
    );

    expect(
      screen.queryByTestId("inline-artifact-frame"),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("code-viewer")).toHaveAttribute(
      "data-language",
      "mermaid",
    );
  });

  it("should render only the first two frames up front and defer the rest to Preview", () => {
    const message = [
      fence("mermaid", "graph TD;A-->B"),
      fence("mermaid", "graph TD;C-->D"),
      fence("mermaid", "graph TD;E-->F"),
    ].join("\n");

    render(
      <SanitizedMarkdown
        chatMessage={message}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(screen.getAllByTestId("inline-artifact-block")).toHaveLength(3);
    expect(screen.getAllByTestId("inline-artifact-frame")).toHaveLength(2);
    expect(screen.getAllByTestId("code-viewer")).toHaveLength(1);
    expect(screen.getAllByTestId("code-viewer")[0]).toHaveTextContent(
      "graph TD;E-->F",
    );
  });

  it("should render every copy of a repeated diagram, up to the cap", () => {
    const same = fence("mermaid", "graph TD;A-->B");

    render(
      <SanitizedMarkdown
        chatMessage={[same, same, same].join("\n")}
        isEmpty={false}
        renderDocuments
      />,
    );

    // Three blocks, two frames: the cap, not the fact that they are identical,
    // is what defers the third.
    expect(screen.getAllByTestId("inline-artifact-block")).toHaveLength(3);
    expect(screen.getAllByTestId("inline-artifact-frame")).toHaveLength(2);
    expect(screen.getAllByTestId("code-viewer")).toHaveLength(1);
  });

  it("should not let repeated fences spend another block's place in the cap", () => {
    const same = fence("mermaid", "graph TD;A-->B");

    render(
      <SanitizedMarkdown
        chatMessage={[same, same, fence("mermaid", "graph TD;C-->D")].join(
          "\n",
        )}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(screen.getAllByTestId("inline-artifact-frame")).toHaveLength(2);
    // The distinct third block is the one deferred, and it is still reachable.
    expect(screen.getAllByTestId("code-viewer")).toHaveLength(1);
    expect(screen.getAllByTestId("code-viewer")[0]).toHaveTextContent(
      "graph TD;C-->D",
    );
  });

  it("should not rebuild a finished diagram's frame while later text streams", () => {
    const done = fence("mermaid", "graph TD;A-->B");
    const { rerender } = render(
      <SanitizedMarkdown
        chatMessage={`${done}\nNow some pro`}
        isEmpty={false}
        renderDocuments
      />,
    );
    const frame = screen.getByTestId("inline-artifact-frame");

    rerender(
      <SanitizedMarkdown
        chatMessage={`${done}\nNow some prose about it`}
        isEmpty={false}
        renderDocuments
      />,
    );

    // Same iframe element: a remount would reload the document and reparse
    // Mermaid on every token of the prose after it.
    expect(screen.getByTestId("inline-artifact-frame")).toBe(frame);
  });

  it("should still render a lone fence inside a 200k-character block", () => {
    const body = `graph TD;\nA[${"x".repeat(200_000)}]-->B`;

    render(
      <SanitizedMarkdown
        chatMessage={fence("mermaid", body)}
        isEmpty={false}
        renderDocuments
      />,
    );

    expect(screen.getByTestId("inline-artifact-frame")).toBeInTheDocument();
  });
});
