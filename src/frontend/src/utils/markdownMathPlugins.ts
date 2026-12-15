import "katex/dist/katex.min.css";
import katex from "katex";
import type { Root } from "mdast";
import type { Extension as FromMarkdownExtension } from "mdast-util-from-markdown";
import type { Math as DisplayMath } from "mdast-util-math";
import type { Extension as MicromarkExtension } from "micromark-util-types";
import { createContext, useContext } from "react";
import type { Options } from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import type { Processor } from "unified";
import type { VFile } from "vfile";
import { layoutMath } from "./markdownMathLayout";
import { latexMathSyntax } from "./markdownMathSyntax";

type MarkdownPlugins = NonNullable<Options["remarkPlugins"]>;

type RemarkParseData = {
  micromarkExtensions?: MicromarkExtension[];
  fromMarkdownExtensions?: FromMarkdownExtension[];
};

const NO_MATH_BLOCKS: MicromarkExtension = { disable: { null: ["mathFlow"] } };

/**
 * Adds LaTeX `\(x\)` / `\[x\]` math to the parser and lays out display math
 * after parsing. Needs remark-math in the same processor.
 */
function remarkLatexMath(
  this: Processor,
  { isStreaming }: { isStreaming: boolean },
) {
  const closed = new WeakSet<DisplayMath>();
  const unmatched = new Set<number>();
  const parser = this.parser;
  // A concrete block suppresses list markers while micromark reads its
  // lines. If any opener was unmatched, restore Markdown in one extra pass
  // with just those openers disabled.
  if (parser) {
    this.parser = (text, file) => {
      unmatched.clear();
      const tree = parser(text, file);
      return unmatched.size ? parser(text, file) : tree;
    };
  }
  const data = this.data() as RemarkParseData;
  data.micromarkExtensions = [
    ...(data.micromarkExtensions ?? []),
    latexMathSyntax(unmatched),
  ];
  // Keep line breaks inside inline math so `\alpha` and `b` on two lines
  // don't merge into one command.
  data.fromMarkdownExtensions = [
    ...(data.fromMarkdownExtensions ?? []),
    {
      canContainEols: ["inlineMath"],
      enter: {
        // The parser checks fence length, indentation and container prefixes.
        // Only the closing fence occurs inside a buffered math block.
        mathFlowFence() {
          if (!this.data.mathFlowInside) return;
          const block = this.stack.find((node) => node.type === "math");
          if (block?.type === "math") closed.add(block);
        },
      },
    },
  ];
  // Parses Markdown that a stray `$$` swallowed, with the message's own
  // parser. `$$` blocks are off there so a chain of stray fences parses once
  // (linear), not once per fence; `$$x$$` alone on a line is still display.
  const parseMarkdown = (text: string): Root => {
    const extensions = data.micromarkExtensions;
    data.micromarkExtensions = [...(extensions ?? []), NO_MATH_BLOCKS];
    try {
      const tree = this.parse(text) as Root;
      layoutMath(tree, text, { closed, isStreaming, parseMarkdown });
      return tree;
    } finally {
      data.micromarkExtensions = extensions;
    }
  };
  return (tree: Root, file: VFile) =>
    layoutMath(tree, String(file), { closed, isStreaming, parseMarkdown });
}

/**
 * Remark plugins shared by the chat Markdown renderers. Only `$$`, `\(` and
 * `\[` open math, so single-dollar prices such as "$5 and $10" stay text.
 */
const chatRemarkPlugins = (isStreaming: boolean): MarkdownPlugins => [
  remarkGfm,
  [remarkMath, { singleDollarTextMath: false }],
  [remarkLatexMath, { isStreaming }],
];

const completePlugins = chatRemarkPlugins(false);
const streamingPlugins = chatRemarkPlugins(true);

export const ChatStreamingContext = createContext(false);

export function useChatRemarkPlugins() {
  return useContext(ChatStreamingContext) ? streamingPlugins : completePlugins;
}

// Chat shows text the user didn't write; without a cap, `\rule{10000em}{1em}`
// or a huge `\kern` draws a box that buries the conversation.
const MAX_FORMULA_SIZE_EM = 20;

// A few bytes of `\def` can expand to millions of tokens and freeze the tab
// (maxExpand doesn't bound it), so a definition makes the whole formula a
// parse error, shown like any malformed TeX.
const NO_MACRO_DEFINITIONS = Object.freeze(
  Object.fromEntries(
    [
      "\\def",
      "\\gdef",
      "\\edef",
      "\\xdef",
      "\\let",
      "\\futurelet",
      "\\newcommand",
      "\\renewcommand",
      "\\providecommand",
    ].map((command) => [
      command,
      () => {
        throw new katex.ParseError(`${command} is not supported in chat`);
      },
    ]),
  ),
);

// KaTeX 0.18 implements both forms of \tag through \tag@literal and \gdef.
// Store just the equation label in the slot KaTeX reads after parsing.
// Keep user definitions disabled and preserve the original argument tokens.
function equationTag(expander: object) {
  const context = expander as {
    consumeArg(): { tokens: unknown[] };
    macros: {
      get(name: string): unknown;
      set(name: string, value: object, global: boolean): void;
    };
  };
  const key = "\\df@tag";
  if (context.macros.get(key)) throw new katex.ParseError("Multiple \\tag");
  // KaTeX stores tokens in reverse order on its expansion stack.
  const { tokens } = context.consumeArg();
  context.macros.set(
    key,
    {
      tokens: [{ text: "}" }, ...tokens, { text: "{" }, { text: "\\text" }],
      numArgs: 0,
    },
    true,
  );
  return "";
}

/**
 * KaTeX typesetting for math nodes. Place it after rehype-raw and
 * rehype-sanitize so the sanitizer never sees (or strips) KaTeX output, keep
 * `trust` off so commands such as `\href` cannot emit links, cap sizes, and
 * block macro definitions.
 */
export const rehypeKatexPlugin: MarkdownPlugins[number] = [
  rehypeKatex,
  {
    trust: false,
    strict: "ignore",
    maxSize: MAX_FORMULA_SIZE_EM,
    // rehype-katex copies the options for each render. KaTeX needs a
    // writable namespace for arrays, colors and equation labels.
    get macros() {
      return { ...NO_MACRO_DEFINITIONS, "\\tag@literal": equationTag };
    },
  },
];
