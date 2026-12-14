// The Code tab flattened every line of an HTML document from its first
// inline <script> onward: Prism wraps script content (newlines included) in
// `span.token` elements, and the global `span.token { display: inline-block }`
// rule turned each newline-only span into an inline box, so the break never
// reached the surrounding line. These tests load the real stylesheet and
// assert no rule makes a newline-bearing token span an inline box.

import fs from "node:fs";
import path from "node:path";
import { render, screen } from "@testing-library/react";
import SimplifiedCodeTabComponent from "..";

const STYLESHEET = path.join(__dirname, "../../../../style/classes.css");

const HTML_WITH_SCRIPT = `<!DOCTYPE html>
<html>
<head>
  <script src="vendor.js"></script>
</head>
<body>
  <script>
    const first = 1;
    const second = 2;
    console.info(first + second);
  </script>
</body>
</html>`;

const MERMAID_SOURCE = `graph TD
  A[Start] --> B{Choice}
  B -->|yes| C[Done]
  B -->|no| A`;

beforeAll(() => {
  const style = document.createElement("style");
  style.textContent = fs.readFileSync(STYLESHEET, "utf8");
  document.head.appendChild(style);
});

const renderCode = (code: string, language: string) => {
  render(<SimplifiedCodeTabComponent code={code} language={language} />);
  const pre = screen
    .getByTestId("chat-code-tab")
    .querySelector("pre") as HTMLPreElement;
  return pre;
};

// A span that carries a newline must stay an inline box-free element, or the
// break is swallowed inside it and the following source lands on one line.
const inlineBlockNewlineSpans = (pre: HTMLElement) =>
  Array.from(pre.querySelectorAll("span")).filter(
    (span) =>
      span.textContent?.includes("\n") &&
      window.getComputedStyle(span).display === "inline-block",
  );

describe("SimplifiedCodeTabComponent newline rendering", () => {
  it("should_keep_every_line_when_html_contains_a_script_block", () => {
    const pre = renderCode(HTML_WITH_SCRIPT, "html");

    expect(pre.textContent?.split("\n")).toHaveLength(
      HTML_WITH_SCRIPT.split("\n").length,
    );
    expect(inlineBlockNewlineSpans(pre)).toHaveLength(0);
  });

  it("should_not_make_script_token_spans_inline_blocks", () => {
    const pre = renderCode(HTML_WITH_SCRIPT, "html");

    const scriptNewlineSpans = Array.from(
      pre.querySelectorAll("span.token"),
    ).filter((span) => span.textContent?.includes("\n"));

    expect(scriptNewlineSpans.length).toBeGreaterThan(0);
    scriptNewlineSpans.forEach((span) => {
      expect(window.getComputedStyle(span).display).not.toBe("inline-block");
    });
  });

  it("should_keep_every_line_of_a_mermaid_source", () => {
    const pre = renderCode(MERMAID_SOURCE, "mermaid");

    expect(pre.textContent?.split("\n")).toHaveLength(
      MERMAID_SOURCE.split("\n").length,
    );
    expect(inlineBlockNewlineSpans(pre)).toHaveLength(0);
  });

  it("should_render_a_single_line_source_unchanged", () => {
    const pre = renderCode('<a href="#">one line</a>', "html");

    expect(pre.textContent).toBe('<a href="#">one line</a>');
  });

  it("should_render_an_empty_source_without_crashing", () => {
    const pre = renderCode("", "html");

    expect(pre.textContent).toBe("");
  });
});
