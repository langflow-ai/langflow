import type {
  Paragraph,
  Parent,
  PhrasingContent,
  Root,
  RootContent,
} from "mdast";
import type { Math as DisplayMath, InlineMath } from "mdast-util-math";

const LINE_START = /\n[ \t]*$/;
const LINE_END = /^[ \t]*\n/;
// The last line of a `$$` block is its closing fence, possibly behind `>`
// quote markers or list indentation.
const CLOSING_FENCE = /(?:^|\n)[\s>]*\$\$+[ \t]*$/;

const sourceOf = (node: RootContent, source: string): string =>
  source.slice(
    node.position?.start.offset ?? 0,
    node.position?.end.offset ?? 0,
  );

const isAloneOnLine = (siblings: PhrasingContent[], index: number): boolean => {
  const before = siblings[index - 1];
  const after = siblings[index + 1];
  const startsLine =
    !before ||
    before.type === "break" ||
    (before.type === "text" && LINE_START.test(before.value));
  const endsLine =
    !after ||
    after.type === "break" ||
    (after.type === "text" && LINE_END.test(after.value));
  return startsLine && endsLine;
};

const isDisplayIntent = (
  siblings: PhrasingContent[],
  index: number,
  source: string,
): boolean => {
  const node = siblings[index];
  if (node.type !== "inlineMath") return false;
  const raw = sourceOf(node, source);
  return (
    raw.startsWith("\\[") ||
    (raw.startsWith("$$") && isAloneOnLine(siblings, index))
  );
};

const toDisplayMath = (node: InlineMath): DisplayMath => ({
  type: "math",
  meta: null,
  value: node.value,
  position: node.position,
  // Same hast shape remark-math gives a `$$` block, so rehype-katex
  // typesets it in display mode.
  data: {
    hName: "pre",
    hChildren: [
      {
        type: "element",
        tagName: "code",
        properties: { className: ["language-math", "math-display"] },
        children: [{ type: "text", value: node.value }],
      },
    ],
  },
});

const trimParagraph = (children: PhrasingContent[]): Paragraph | null => {
  const trimmed = children.map((child, index) => {
    if (child.type !== "text") return child;
    let value = child.value;
    if (index === 0) value = value.trimStart();
    if (index === children.length - 1) value = value.trimEnd();
    return { ...child, value };
  });
  const hasContent = trimmed.some(
    (child) => child.type !== "text" || child.value !== "",
  );
  return hasContent ? { type: "paragraph", children: trimmed } : null;
};

// Splits the paragraph around display math instead of inserting line breaks
// into the source, so the list, quote or table around it keeps its shape.
const layoutParagraph = (
  paragraph: Paragraph,
  source: string,
): RootContent[] => {
  const { children } = paragraph;
  if (!children.some((_, index) => isDisplayIntent(children, index, source)))
    return [paragraph];

  const blocks: RootContent[] = [];
  let run: PhrasingContent[] = [];
  const flush = () => {
    const part = trimParagraph(run);
    if (part) blocks.push(part);
    run = [];
  };
  children.forEach((child, index) => {
    if (
      child.type === "inlineMath" &&
      isDisplayIntent(children, index, source)
    ) {
      flush();
      blocks.push(toDisplayMath(child));
    } else {
      run.push(child);
    }
  });
  flush();
  return blocks;
};

type ParseMarkdown = (text: string) => Root;

// TeX display math can't hold a blank line, so an unclosed `$$` whose content
// has one is a stray fence, not a formula still streaming.
const BLANK_LINE = /(?:^|\n)[ \t]*\n/;

// A `$$` block with no closing fence is either still streaming (KaTeX would
// show a red error until the fence arrives, so keep it as plain text) or a
// stray fence, which shows as text while the rest renders as Markdown.
const layoutUnclosedMath = (
  node: DisplayMath,
  source: string,
  parseMarkdown: ParseMarkdown,
): RootContent[] => {
  const [openingFence, ...rest] = sourceOf(node, source).split("\n");
  if (CLOSING_FENCE.test(`\n${rest.join("\n")}`)) return [node];
  if (!BLANK_LINE.test(node.value))
    return [
      {
        type: "paragraph",
        children: [{ type: "text", value: `${openingFence}\n${node.value}` }],
      },
    ];
  return [
    { type: "paragraph", children: [{ type: "text", value: openingFence }] },
    ...parseMarkdown(node.value).children,
  ];
};

const layoutChildren = (
  parent: Parent,
  source: string,
  parseMarkdown: ParseMarkdown,
): void => {
  parent.children = parent.children.flatMap((child): RootContent[] => {
    if (child.type === "paragraph") return layoutParagraph(child, source);
    if (child.type === "math")
      return layoutUnclosedMath(child, source, parseMarkdown);
    if ("children" in child) layoutChildren(child, source, parseMarkdown);
    return [child];
  });
};

/**
 * Decides how math is laid out after parsing: `\[x\]` and a line holding only
 * `$$x$$` become display math, other math stays inline, an unclosed `$$`
 * block stays text, and Markdown after a stray `$$` is parsed again.
 */
export const layoutMath = (
  tree: Root,
  source: string,
  parseMarkdown: ParseMarkdown,
): void => layoutChildren(tree, source, parseMarkdown);
