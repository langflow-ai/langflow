// Real remark-math -> rehype-katex pipeline: math must not break the Markdown
// structure around it (lists, quotes, headings, code).
jest.unmock("react-markdown");

import { render } from "@testing-library/react";
import { SanitizedMarkdown } from "../index";

jest.mock("@/components/core/codeTabsComponent", () => ({
  __esModule: true,
  default: ({ code }: { code: string }) => <pre>{code}</pre>,
}));
jest.mock("remark-gfm", () => () => {});

const renderMarkdown = (text: string) =>
  render(<SanitizedMarkdown chatMessage={text} isEmpty={false} />).container;

const texOf = (container: HTMLElement) =>
  Array.from(
    container.querySelectorAll('annotation[encoding="application/x-tex"]'),
  ).map((node) => node.textContent);

describe("chat math inside Markdown structure", () => {
  it("should_render_inline_math_when_inside_headings_lists_and_after_a_rule", () => {
    const container = renderMarkdown(
      [
        "### Area \\(r^2\\)",
        "",
        "- item \\(a\\)",
        "- item $$b$$",
        "",
        "1. step \\(c\\)",
        "",
        "---",
        "",
        "end",
      ].join("\n"),
    );

    expect(container.querySelector("h3 .katex")).not.toBeNull();
    expect(container.querySelectorAll("ul li .katex")).toHaveLength(2);
    expect(container.querySelector("ol li .katex")).not.toBeNull();
    expect(container.querySelector("hr")).not.toBeNull();
    expect(texOf(container)).toEqual(["r^2", "a", "b", "c"]);
  });

  it("should_keep_the_list_intact_when_an_item_holds_display_math", () => {
    const container = renderMarkdown(
      "1. Compute the square:\n   \\[x^2+1\\]\n2. Then add one.",
    );

    const lists = container.querySelectorAll("ol");
    expect(lists).toHaveLength(1);
    const items = lists[0].querySelectorAll(":scope > li");
    expect(items).toHaveLength(2);
    expect(items[0].querySelector(".katex-display, .katex")).not.toBeNull();
    expect(items[1]).toHaveTextContent("Then add one.");
  });

  it("should_keep_the_quote_intact_when_it_holds_display_math", () => {
    const container = renderMarkdown("> Note: \\[a+b\\] end\n> more quote");

    const quotes = container.querySelectorAll("blockquote");
    expect(quotes).toHaveLength(1);
    expect(quotes[0].querySelector(".katex")).not.toBeNull();
    expect(quotes[0]).toHaveTextContent("end");
    expect(quotes[0]).toHaveTextContent("more quote");
  });

  it("should_keep_delimiters_literal_when_inside_an_indented_code_block", () => {
    const container = renderMarkdown(
      'Text:\n\n    pattern = r"\\(\\d+\\)"\n    $$x$$\n',
    );

    expect(container.querySelector("pre")).toHaveTextContent(
      'pattern = r"\\(\\d+\\)" $$x$$',
    );
    expect(container.querySelector(".katex")).toBeNull();
  });

  it("should_render_two_formulas_when_inline_delimiters_are_adjacent", () => {
    const container = renderMarkdown("Pair \\(a\\)\\(b\\) and \\(x\\)$5 fee");

    expect(container.querySelector(".katex-error")).toBeNull();
    expect(texOf(container)).toEqual(["a", "b", "x"]);
    expect(container).toHaveTextContent("$5 fee");
  });

  it("should_not_rewrite_text_when_delimiters_are_unmatched_across_paragraphs", () => {
    const container = renderMarkdown("Use \\( to open.\n\nAnd \\) to close.");

    expect(container).not.toHaveTextContent("$$");
    expect(container.querySelector(".katex")).toBeNull();
  });

  it("should_start_a_new_formula_when_an_unclosed_opener_meets_another_opener", () => {
    const container = renderMarkdown(
      "Open \\(a then \\(b\\) and \\[c then \\(d\\)",
    );

    expect(texOf(container)).toEqual(["b", "d"]);
    // An unmatched `\(` is a Markdown escape, so it shows as "(".
    expect(container).toHaveTextContent("Open (a then");
    expect(container).toHaveTextContent("and [c then");
  });

  it("should_keep_escaped_and_doubled_backslashes_when_openers_are_rejected", () => {
    const container = renderMarkdown("\\(a\\)\\(b\\) \\\\(c \\(\\\\\\)");

    expect(texOf(container)).toEqual(["a", "b", "\\\\"]);
    expect(container).toHaveTextContent("\\(c");
  });

  it("should_parse_in_linear_time_when_a_message_has_thousands_of_unclosed_openers", () => {
    const text = "a \\( b ".repeat(8000);
    const started = performance.now();
    const container = renderMarkdown(text);

    expect(performance.now() - started).toBeLessThan(1000);
    expect(container.querySelector(".katex")).toBeNull();
    expect(container.textContent).toBe("a ( b ".repeat(8000).trim());
  });

  it("should_render_every_paragraph_in_linear_time_when_stray_fences_chain", () => {
    // `$$ a` can open a block but never close one, so each fence is unclosed.
    const text = "$$ a\n\n**ok**\n\n".repeat(2000);
    const started = performance.now();
    const container = renderMarkdown(text);

    expect(performance.now() - started).toBeLessThan(2000);
    expect(container.querySelectorAll("strong")).toHaveLength(2000);
    expect(container.querySelectorAll("p")).toHaveLength(4000);
    expect(container.querySelector(".katex, .katex-error")).toBeNull();
  });
});
