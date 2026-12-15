// Registers the `mathText*` token types this construct emits.
import type {} from "micromark-extension-math";
import type {
  Code,
  Construct,
  Effects,
  Extension,
  State,
  Token,
  TokenizeContext,
} from "micromark-util-types";

const BACKSLASH = 92;
// `\(` closes with `\)`, `\[` closes with `\]`.
const CLOSER_BY_OPENER: Readonly<Record<number, number>> = { 40: 41, 91: 93 };

// micromark encodes CR, LF and CRLF as negative codes below -2.
const isLineEnding = (code: Code): boolean => code !== null && code < -2;

/**
 * Tokenizes LaTeX `\(x\)` and `\[x\]` as the `mathText` tokens remark-math
 * already turns into inline math. Because this runs inside the Markdown
 * parser, code spans, code blocks, escaped `\\(` and paragraph boundaries are
 * handled by Markdown itself.
 */
function tokenizeLatexMath(effects: Effects, ok: State, nok: State): State {
  let closer: number | undefined;
  let hasData = false;
  let backslash: Token;

  const start: State = (code) => {
    effects.enter("mathText");
    effects.enter("mathTextSequence");
    effects.consume(code);
    return open;
  };

  const open: State = (code) => {
    closer = code === null ? undefined : CLOSER_BY_OPENER[code];
    if (closer === undefined) return nok(code);
    effects.consume(code);
    effects.exit("mathTextSequence");
    return between;
  };

  const between: State = (code) => {
    if (code === null) return nok(code);
    if (isLineEnding(code)) {
      effects.enter("lineEnding");
      effects.consume(code);
      effects.exit("lineEnding");
      return between;
    }
    if (code === BACKSLASH) {
      backslash = effects.enter("mathTextSequence");
      effects.consume(code);
      return afterBackslash;
    }
    effects.enter("mathTextData");
    return data(code);
  };

  const data: State = (code) => {
    if (code === null || code === BACKSLASH || isLineEnding(code)) {
      effects.exit("mathTextData");
      return between(code);
    }
    hasData = true;
    effects.consume(code);
    return data;
  };

  const afterBackslash: State = (code) => {
    if (code === closer) {
      if (!hasData) return nok(code);
      effects.consume(code);
      effects.exit("mathTextSequence");
      effects.exit("mathText");
      return ok;
    }
    // A nested opener is invalid TeX; stopping here lets it start its own
    // formula, so each opener scans only to the next one (linear, not
    // quadratic, on text full of unclosed `\(`).
    if (code !== null && CLOSER_BY_OPENER[code] !== undefined) return nok(code);
    // Not the closer: the backslash starts a TeX command such as `\frac`.
    backslash.type = "mathTextData";
    hasData = true;
    if (code !== BACKSLASH) return data(code);
    // `\\` is a TeX line break, so a following `)` or `]` is content.
    effects.consume(code);
    effects.exit("mathTextData");
    return between;
  };

  return start;
}

// Standalone display brackets must claim their lines before Markdown
// interprets a leading + or - as a list, or = as a heading underline.
function tokenizeDisplayBlock(
  this: TokenizeContext,
  effects: Effects,
  ok: State,
  nok: State,
  unmatched: Set<number>,
): State {
  const offset = this.now().offset;
  if (unmatched.has(offset)) return nok;
  const fallback: State = (code) => {
    unmatched.add(offset);
    return nok(code);
  };
  let hasContent = false;
  const start: State = (code) => {
    effects.enter("mathFlow");
    effects.enter("mathFlowFence");
    effects.consume(code);
    return bracket;
  };
  const bracket: State = (code) => {
    if (code !== 91) return nok(code);
    effects.consume(code);
    return afterOpen;
  };
  const afterOpen: State = (code) => {
    if (code === 32 || code === -2 || code === -1) {
      effects.consume(code);
      return afterOpen;
    }
    if (!isLineEnding(code)) return nok(code);
    effects.exit("mathFlowFence");
    if (this.interrupt) return ok(code);
    return newline(code);
  };
  const newline: State = (code) => {
    effects.enter("lineEnding");
    effects.consume(code);
    effects.exit("lineEnding");
    return lineStart;
  };
  const lineStart: State = (code) => {
    if (
      code === null ||
      isLineEnding(code) ||
      this.parser.lazy[this.now().line]
    )
      return fallback(code);
    effects.enter("mathFlowValue");
    return line(code);
  };
  const line: State = (code) => {
    if (code !== null && !isLineEnding(code)) {
      effects.consume(code);
      return line;
    }
    const token = effects.exit("mathFlowValue");
    const text = this.sliceSerialize(token).trim();
    if (text === "\\]" && hasContent) {
      token.type = "mathFlowFence";
      effects.exit("mathFlow");
      return ok(code);
    }
    // Give an unmatched opener back to Markdown. A second opener starts
    // its own block and bounds the work on a chain of incomplete formulas.
    if (
      !text ||
      text.startsWith("\\[") ||
      text.startsWith("```") ||
      text.startsWith("~~~") ||
      code === null
    )
      return fallback(code);
    hasContent = true;
    return newline(code);
  };
  return start;
}

const latexMathConstruct: Construct = {
  name: "latexMath",
  tokenize: tokenizeLatexMath,
};

/** micromark extension that parses `\(x\)` and `\[x\]` as math. */
export const latexMathSyntax = (unmatched: Set<number>): Extension => ({
  flow: {
    [BACKSLASH]: {
      name: "latexDisplay",
      concrete: true,
      tokenize(effects, ok, nok) {
        return tokenizeDisplayBlock.call(this, effects, ok, nok, unmatched);
      },
    },
  },
  text: { [BACKSLASH]: latexMathConstruct },
});
