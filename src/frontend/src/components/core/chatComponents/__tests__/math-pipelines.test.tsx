// Runs the real remark-gfm -> remark-math -> rehype-katex pipeline; the
// global react-markdown and remark-gfm stubs are lifted, and the math plugins
// and KaTeX are never mocked here.
jest.unmock("react-markdown");
jest.unmock("remark-gfm");

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { render, within } from "@testing-library/react";
import { SanitizedMarkdown } from "@/components/core/sanitizedMarkdown";
import { ChatStreamingContext } from "@/utils/markdownMathPlugins";
import ContentDisplay from "../ContentDisplay";
import { ToolOutputDisplay } from "../ToolOutputDisplay";

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: () => null,
  ForwardedIconComponent: () => null,
}));
jest.mock("@/components/core/codeTabsComponent", () => ({
  __esModule: true,
  default: ({ code }: { code: string }) => <pre>{code}</pre>,
}));
jest.mock("../DurationDisplay", () => ({
  __esModule: true,
  default: () => null,
}));

const renderers = {
  sanitized: (text: string) => (
    <SanitizedMarkdown chatMessage={text} isEmpty={false} />
  ),
  content: (text: string) => (
    <ContentDisplay content={{ type: "text", text }} chatId="math-test" />
  ),
  tool: (text: string) => <ToolOutputDisplay output={text} />,
};

const texOf = (container: HTMLElement) =>
  Array.from(
    container.querySelectorAll('annotation[encoding="application/x-tex"]'),
  ).map((node) => node.textContent);

for (const [name, renderer] of Object.entries(renderers)) {
  describe(`${name} math pipeline`, () => {
    it("renders inline and display equations", () => {
      const { container } = render(
        renderer("Result: $$x^2$$.\n\n$$\n\\frac{1}{2}\n$$"),
      );
      expect(container.querySelectorAll(".katex")).toHaveLength(2);
      expect(container.querySelectorAll(".katex-display")).toHaveLength(1);
      expect(container.querySelector("math")).not.toBeNull();
    });

    it("renders \\( \\) inline and \\[ \\] as a display formula", () => {
      const { container } = render(
        renderer("Inline: \\(E=mc^2\\) done.\n\n\\[\\sqrt{a^2+b^2}\\]"),
      );
      expect(container.querySelectorAll(".katex")).toHaveLength(2);
      const display = container.querySelectorAll(".katex-display");
      expect(display).toHaveLength(1);
      expect(display[0].querySelector(".sqrt")).not.toBeNull();
      expect(texOf(container)).toEqual(["E=mc^2", "\\sqrt{a^2+b^2}"]);
      expect(container).toHaveTextContent("Inline:");
      expect(container).not.toHaveTextContent("\\(");
    });

    it("renders inline and display math while leaving single dollars literal", () => {
      const { container } = render(
        renderer("Inline: $E=mc^2$ and \\(E=mc^2\\)\n$$\\int_0^1 x^2\\,dx$$"),
      );
      expect(container).toHaveTextContent("Inline: $E=mc^2$");
      const display = container.querySelectorAll(".katex-display");
      expect(display).toHaveLength(1);
      expect(texOf(container)).toEqual(["E=mc^2", "\\int_0^1 x^2\\,dx"]);
    });

    it("keeps TeX backslashes, the thin space and \\frac", () => {
      const { container } = render(
        renderer("Area $$\\int_0^1 x^2\\,dx = \\frac{1}{3}$$ total"),
      );
      expect(texOf(container)).toEqual(["\\int_0^1 x^2\\,dx = \\frac{1}{3}"]);
      expect(container.querySelector(".mspace")).not.toBeNull();
      expect(container.querySelector(".mfrac")).not.toBeNull();
    });

    it("leaves single-dollar text literal", () => {
      const { container } = render(
        renderer("Plan costs $5 and $10 per seat. Also $E=mc^2$ here."),
      );
      expect(container).toHaveTextContent(
        "Plan costs $5 and $10 per seat. Also $E=mc^2$ here.",
      );
      expect(container.querySelector(".katex")).toBeNull();
    });

    it("keeps delimiters in code and escaped backslashes literal", () => {
      const { container } = render(
        renderer(
          [
            "```python",
            'pattern = r"\\(\\d+\\)"',
            "```",
            "",
            "Escaped: \\\\(not math\\\\)",
            "",
            "Already math: $$a$$ and \\(b\\)",
            "",
            "Code: `$$x$$` and `\\(y\\)`",
          ].join("\n"),
        ),
      );
      expect(container.querySelector("pre")).toHaveTextContent(
        'pattern = r"\\(\\d+\\)"',
      );
      expect(container).toHaveTextContent("Escaped: \\(not math\\)");
      expect(texOf(container)).toEqual(["a", "b"]);
      const inlineCode = Array.from(container.querySelectorAll("code")).map(
        (node) => node.textContent,
      );
      expect(inlineCode).toEqual(expect.arrayContaining(["$$x$$", "\\(y\\)"]));
    });

    it("renders math fences and rejects TeX links", () => {
      const { container } = render(
        renderer("```math\nx^2\n```\n\n$$\\href{javascript:alert(1)}{click}$$"),
      );
      expect(container.querySelector(".katex-display")).not.toBeNull();
      expect(container.querySelector(".katex a")).toBeNull();
      expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
      expect(container).toHaveTextContent("click");
    });

    it("shows malformed TeX as an error and still renders the rest", () => {
      const { container } = render(
        renderer("Before $$\\frac{1}{$$ after **bold** and $$y$$"),
      );
      expect(container.querySelector(".katex-error")).not.toBeNull();
      expect(container).toHaveTextContent("Before");
      expect(container.querySelector("strong")).toHaveTextContent("bold");
      expect(texOf(container)).toEqual(["y"]);
      expect(container).not.toHaveTextContent("security sanitization");
    });

    it("keeps lists, quotes and tables intact around math", () => {
      const { container } = render(
        renderer(
          [
            "1. Compute the square:",
            "   \\[x^2+1\\]",
            "2. Then add one.",
            "",
            "> Quote with \\[a+b\\] inside",
            "> second quote line",
            "",
            "| a | b |",
            "|---|---|",
            "| \\(x\\) | \\[y\\] |",
          ].join("\n"),
        ),
      );
      const items = container.querySelectorAll("ol > li");
      expect(container.querySelectorAll("ol")).toHaveLength(1);
      expect(items).toHaveLength(2);
      expect(items[0].querySelector(".katex-display")).not.toBeNull();
      expect(items[1]).toHaveTextContent("Then add one.");
      const quotes = container.querySelectorAll("blockquote");
      expect(quotes).toHaveLength(1);
      expect(quotes[0].querySelector(".katex-display")).not.toBeNull();
      expect(quotes[0]).toHaveTextContent("second quote line");
      const cells = container.querySelectorAll("td");
      expect(cells).toHaveLength(2);
      expect(texOf(cells[0] as HTMLElement)).toEqual(["x"]);
      expect(texOf(cells[1] as HTMLElement)).toEqual(["y"]);
      expect(cells[1].querySelector(".katex-display")).toBeNull();
    });

    it("keeps delimiters literal inside an indented code block", () => {
      const { container } = render(
        renderer('Text:\n\n    pattern = r"\\(\\d+\\)"\n    $$x$$\n'),
      );
      // ContentDisplay and ToolOutputDisplay show an unlabelled block as <code>.
      expect(container.querySelector("pre, code")).toHaveTextContent(
        'pattern = r"\\(\\d+\\)" $$x$$',
      );
      expect(container.querySelector(".katex")).toBeNull();
    });

    it("renders adjacent formulas and a dollar right after a formula", () => {
      const { container } = render(
        renderer("Pair \\(a\\)\\(b\\) and \\(x\\)$5 fee"),
      );
      expect(container.querySelector(".katex-error")).toBeNull();
      expect(texOf(container)).toEqual(["a", "b", "x"]);
      expect(container).toHaveTextContent("$5 fee");
    });

    it("leaves delimiters that are unmatched within a paragraph as text", () => {
      const { container } = render(
        renderer("Use \\( to open.\n\nAnd \\) to close. Empty \\(\\) too."),
      );
      expect(container.querySelector(".katex")).toBeNull();
      expect(container).toHaveTextContent("Use ( to open.");
      expect(container).toHaveTextContent("And ) to close. Empty () too.");
    });

    it("keeps TeX line breaks and newlines inside a formula", () => {
      const { container } = render(
        renderer("Matrix \\(\\alpha\nb\\) and\n\n\\[a \\\\ b\\]"),
      );
      expect(texOf(container)).toEqual(["\\alpha\nb", "a \\\\ b"]);
    });

    it("caps the size of rules and spaces in untrusted formulas", () => {
      const { container } = render(
        renderer("Box $$\\rule{10000em}{10000em}\\kern10000em x$$ end"),
      );
      const styles = [".katex-rule", ".mspace"].map(
        (selector) => container.querySelector<HTMLElement>(selector)?.style,
      );
      const sizes = styles.flatMap((style) =>
        Array.from(style?.cssText.matchAll(/(-?[\d.]+)em/g) ?? [], (m) =>
          Math.abs(Number(m[1])),
        ),
      );
      expect(styles.every(Boolean)).toBe(true);
      expect(sizes.length).toBeGreaterThan(0);
      expect(Math.max(...sizes)).toBeLessThanOrEqual(20);
      expect(container.querySelector(".katex-html")?.innerHTML).not.toContain(
        "10000em",
      );
    });

    it.each(["\n", "\r\n", "\r"])("respects %j line endings", (eol) => {
      const { container } = render(
        renderer(
          ["before", "$$x$$", "after", "$$", "y", "$$", "$$", "**bold**"].join(
            eol,
          ),
        ),
      );
      expect(texOf(container)).toEqual(["x", "y"]);
      expect(container.querySelectorAll(".katex-display")).toHaveLength(2);
      expect(container.querySelector("strong")).toHaveTextContent("bold");
    });

    it.each(["+ y^2", "- y^2", "="])("keeps %s inside bracket math", (line) => {
      const formula = ["x^2", line, "z^2"].join("\n");
      const { container } = render(
        renderer("Before\n\\[\n" + formula + "\n\\]\nAfter"),
      );
      expect(texOf(container)).toEqual([formula]);
      expect(container.querySelector(".katex-display")).not.toBeNull();
      expect(container.querySelector("li, h1")).toBeNull();
      expect(container).toHaveTextContent("After");
    });

    it("preserves containers and code around bracket blocks", () => {
      const { container } = render(
        renderer(
          "> \\[\n> a\n> - b\n> \\]\n\n1. \\[\n   a\n   + b\n   \\]\n2. end\n\n" +
            "```text\n\\[\na\n- b\n\\]\n```",
        ),
      );
      expect(texOf(container)).toEqual(["a\n- b", "a\n+ b"]);
      expect(
        container.querySelector("blockquote .katex-display"),
      ).not.toBeNull();
      expect(container.querySelector("ol .katex-display")).not.toBeNull();
      expect(container.querySelectorAll("ol > li")).toHaveLength(2);
      expect(container.querySelector("pre")).toHaveTextContent("\\[ a - b \\]");
    });

    it("keeps Markdown after an unmatched bracket opener", () => {
      const { container } = render(
        renderer("\\[\nx\n- item **one**\n- item two\n\n\\[y\\]"),
      );
      expect(container.querySelectorAll("li")).toHaveLength(2);
      expect(container.querySelector("strong")).toHaveTextContent("one");
      expect(texOf(container)).toEqual(["y"]);
    });

    it("uses the parser's closing fence length and indentation", () => {
      for (const closing of ["$$", "    $$$$"]) {
        const { container } = render(renderer("$$$$\nx\n" + closing));
        expect(container.querySelector(".katex, .katex-error")).toBeNull();
        expect(container).toHaveTextContent("$$$$ x " + closing.trim());
      }
      const { container } = render(
        renderer("$$$$\nx\n$$$$$\n\n> $$\n> y\n> $$"),
      );
      expect(texOf(container)).toEqual(["x", "y"]);
    });

    it.each([
      "\\begin{pmatrix}a&b\\\\c&d\\end{pmatrix}",
      "\\begin{aligned}x&=1\\\\y&=2\\end{aligned}",
      "\\begin{array}{cc}a&b\\end{array}",
      "\\color{red}x",
    ])("renders %s without changing the next equation", (tex) => {
      const { container } = render(renderer("\\[" + tex + "\\]\n\n\\(y\\)"));
      expect(container.querySelector(".katex-error")).toBeNull();
      expect(texOf(container)).toEqual([tex, "y"]);
      expect(container.querySelector("p .katex [style*='red']")).toBeNull();
    });

    it("isolates equation tags and preserves starred tags", () => {
      const { container } = render(
        renderer("\\[x\\tag{1}\\]\n\n\\[y\\tag*{A}\\]\n\n\\[z\\]"),
      );
      expect(texOf(container)).toEqual(["x\\tag{1}", "y\\tag*{A}", "z"]);
      const tags = container.querySelectorAll(".katex-html .katex-tag");
      expect(tags).toHaveLength(2);
      expect(tags[0]).toHaveTextContent("(1)");
      expect(tags[1].textContent?.trim()).toBe("A");
    });

    it("rejects duplicate tags and user definitions in tagged math", () => {
      const { container } = render(
        renderer("\\[a\\tag{1}\\tag{2}\\]\n\n\\[b\\tag{1}\\gdef\\b{y}\\]"),
      );
      expect(container.querySelectorAll(".katex-error")).toHaveLength(2);
    });

    const streaming = (message: string) => (
      <ChatStreamingContext.Provider value={true}>
        {renderer(message)}
      </ChatStreamingContext.Provider>
    );

    it("renders the rest of a completed message after a stray fence", () => {
      const message = "$$\n**bold**\n- one\n- two";
      const { container, rerender } = render(streaming(message));
      expect(container.querySelector("strong, li, .katex-error")).toBeNull();
      rerender(
        <ChatStreamingContext.Provider value={false}>
          {renderer(message)}
        </ChatStreamingContext.Provider>,
      );
      expect(container).toHaveTextContent("$$");
      expect(container.querySelector("strong")).toHaveTextContent("bold");
      expect(container.querySelectorAll("li")).toHaveLength(2);
    });

    it("shows an unclosed $$ block as text while it streams", () => {
      const { container } = render(streaming("Working:\n\n$$\n\\frac{1}{"));
      expect(container.querySelector(".katex-error")).toBeNull();
      expect(container.querySelector(".katex")).toBeNull();
      expect(container).toHaveTextContent("$$ \\frac{1}{");
    });

    it("renders Markdown after a stray $$ instead of swallowing it", () => {
      const { container } = render(
        renderer(
          "Total: \n\n$$\n\nThanks! See **notes** below.\n\n- one\n- two",
        ),
      );
      expect(within(container).getByText("$$")).not.toHaveTextContent("Thanks");
      expect(
        container.querySelector("strong")?.parentElement,
      ).toHaveTextContent(/^Thanks! See notes below\.$/);
      expect(container.querySelectorAll("ul > li")).toHaveLength(2);
      expect(container.querySelector(".katex, .katex-error")).toBeNull();
    });

    it("renders a heading and list after a stray $$ with text under it", () => {
      const { container } = render(
        renderer("text\n$$\nx\n\n## Heading\n\n- item \\(y\\)"),
      );
      expect(container.querySelector("h2")).toHaveTextContent("Heading");
      expect(container.querySelector("ul > li")).toHaveTextContent("item");
      expect(texOf(container)).toEqual(["y"]);
      expect(container).toHaveTextContent("$$");
      expect(container.querySelector(".katex-error")).toBeNull();
    });

    it("keeps a multi-line formula that is still streaming as text", () => {
      const { container } = render(
        streaming("Working:\n\n$$\n\\frac{1}{2}\n+ \\sqrt{"),
      );
      expect(container.querySelector(".katex, .katex-error")).toBeNull();
      expect(container.querySelector("ul")).toBeNull();
      expect(container).toHaveTextContent("$$ \\frac{1}{2} + \\sqrt{");
    });

    it("refuses macro definitions so a definition bomb cannot freeze the tab", () => {
      // Short lines, so tool output doesn't show it as preformatted text.
      const body = `${"x".repeat(100)}\n`.repeat(10);
      const uses = `${"\\a".repeat(20)}\n`.repeat(5);
      const bomb = `\\(\\def\\a{\n${body}}\n${uses}\\)`;
      const started = performance.now();
      const { container } = render(
        renderer(
          `Before ${bomb}\n\nAfter \\(\\frac{1}{2}\\sqrt{x}\\neq\\mathbb{R}\\,a\\)`,
        ),
      );
      expect(performance.now() - started).toBeLessThan(1000);
      expect(container.querySelector(".katex-error")).toHaveAttribute(
        "title",
        expect.stringContaining("\\def is not supported"),
      );
      expect(container.textContent?.length).toBeLessThan(5000);
      expect(texOf(container)).toEqual([
        "\\frac{1}{2}\\sqrt{x}\\neq\\mathbb{R}\\,a",
      ]);
    });

    // Each formula renders "y" when its definition is allowed.
    it.each([
      "\\def\\b{y}\\b",
      "\\gdef\\b{y}\\b",
      "\\edef\\b{y}\\b",
      "\\xdef\\b{y}\\b",
      "\\let\\b=y\\b",
      "\\futurelet\\b\\relax y\\b",
      "\\newcommand{\\b}{y}\\b",
      "\\renewcommand{\\frac}{y}\\frac",
      "\\providecommand{\\b}{y}\\b",
      "\\global\\def\\b{y}\\b",
    ])(
      "refuses the definition in %s and keeps it out of later messages",
      (tex) => {
        const first = render(renderer(`\\(${tex}\\)`)).container;
        const later = render(renderer("\\(\\b\\)")).container;
        expect(first.querySelector(".katex-error")).not.toBeNull();
        expect(first.querySelector(".katex")).toBeNull();
        // Undefined, so KaTeX prints the command name instead of "y".
        expect(later.querySelector(".katex-html")).toHaveTextContent("\\b");
      },
    );

    // One formula per line: tool output shows any line over 120 characters
    // as preformatted text, which is existing behavior outside this change.
    it("renders every formula in a long message", () => {
      const text = Array.from(
        { length: 25 },
        (_, i) => `Step ${i}: \\(x_{${i}}\\)`,
      ).join("\n\n");
      const { container } = render(renderer(text));
      expect(container.querySelectorAll(".katex")).toHaveLength(25);
    });
  });
}

describe("math rendering side effects", () => {
  // Jest mocks CSS imports, so the stylesheet is read from disk.
  const css = readFileSync(
    join(__dirname, "../../../../style/classes.css"),
    "utf8",
  );

  it("centers display math at full width and scrolls it when too wide", () => {
    expect(css).toMatch(
      /\.markdown \.katex-display \{[^}]*width: 100%;[^}]*max-width: 100%;[^}]*overflow-x: auto;/,
    );
  });

  it("scrolls a wide inline formula without moving it off the baseline", () => {
    expect(css).toMatch(
      /\.markdown :not\(\.katex-display\) > \.katex \{[^}]*display: inline-flex;[^}]*max-width: 100%;[^}]*overflow-x: auto;/,
    );
  });

  it("gives inline formulas room for KaTeX's 2px script overhang", () => {
    expect(css).toMatch(
      /\.markdown :not\(\.katex-display\) > \.katex \{[^}]*padding-right: 2px;[^}]*margin-right: -2px;/,
    );
  });
});
