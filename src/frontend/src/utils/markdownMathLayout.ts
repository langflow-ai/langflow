import type {
  Paragraph,
  Parent,
  PhrasingContent,
  Root,
  RootContent,
} from "mdast";
import type { Math as DisplayMath, InlineMath } from "mdast-util-math";

const LINE_START = /[\r\n][ \t]*$/;
const LINE_END = /^[ \t]*[\r\n]/;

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

type LayoutOptions = {
  closed: WeakSet<DisplayMath>;
  isStreaming: boolean;
  parseMarkdown: (text: string) => Root;
};

const layoutUnclosedMath = (
  node: DisplayMath,
  source: string,
  { isStreaming, parseMarkdown }: LayoutOptions,
): RootContent[] => {
  const [openingFence] = sourceOf(node, source).split(/[\r\n]/, 1);
  const text = isStreaming ? openingFence + "\n" + node.value : openingFence;
  const fence: Paragraph = {
    type: "paragraph",
    children: [{ type: "text", value: text }],
  };
  // Reparse the text after a stray fence only once the message is complete.
  if (isStreaming || !node.value) return [fence];
  return [fence, ...parseMarkdown(node.value).children];
};

export const layoutMath = (
  parent: Parent,
  source: string,
  options: LayoutOptions,
): void => {
  parent.children = parent.children.flatMap((child): RootContent[] => {
    if (child.type === "paragraph") return layoutParagraph(child, source);
    if (child.type === "math" && !options.closed.has(child))
      return layoutUnclosedMath(child, source, options);
    if ("children" in child) layoutMath(child, source, options);
    return [child];
  });
};
