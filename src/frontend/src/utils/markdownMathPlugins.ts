import "katex/dist/katex.min.css";
import katex from "katex";
import type { Root } from "mdast";
import type { Extension as FromMarkdownExtension } from "mdast-util-from-markdown";
import type { Extension as MicromarkExtension } from "micromark-util-types";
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
function remarkLatexMath(this: Processor) {
  const data = this.data() as RemarkParseData;
  data.micromarkExtensions = [
    ...(data.micromarkExtensions ?? []),
    latexMathSyntax,
  ];
  // Keep line breaks inside inline math so `\alpha` and `b` on two lines
  // don't merge into one command.
  data.fromMarkdownExtensions = [
    ...(data.fromMarkdownExtensions ?? []),
    { canContainEols: ["inlineMath"] },
  ];
  // Parses Markdown that a stray `$$` swallowed, with the message's own
  // parser. `$$` blocks are off there so a chain of stray fences parses once
  // (linear), not once per fence; `$$x$$` alone on a line is still display.
  const parseMarkdown = (text: string): Root => {
    const extensions = data.micromarkExtensions;
    data.micromarkExtensions = [...(extensions ?? []), NO_MATH_BLOCKS];
    try {
      const tree = this.parse(text) as Root;
      layoutMath(tree, text, parseMarkdown);
      return tree;
    } finally {
      data.micromarkExtensions = extensions;
    }
  };
  return (tree: Root, file: VFile) =>
    layoutMath(tree, String(file), parseMarkdown);
}

/**
 * Remark plugins shared by the chat Markdown renderers. Only `$$`, `\(` and
 * `\[` open math, so single-dollar prices such as "$5 and $10" stay text.
 */
export const chatRemarkPlugins: MarkdownPlugins = [
  remarkGfm,
  [remarkMath, { singleDollarTextMath: false }],
  remarkLatexMath,
];

// Chat shows text the user didn't write; without a cap, `\rule{10000em}{1em}`
// or a huge `\kern` draws a box that buries the conversation.
const MAX_FORMULA_SIZE_EM = 20;

// A few bytes of `\def` can expand to millions of tokens and freeze the tab
// (maxExpand doesn't bound it), so a definition makes the whole formula a
// parse error, shown like any malformed TeX. Frozen because KaTeX writes
// global definitions into this object, which every message shares.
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
    macros: NO_MACRO_DEFINITIONS,
  },
];
