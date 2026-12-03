/** One fenced code block of a markdown message. */
export interface FencedBlock {
  /** 1-based line of the opening fence, which is what the markdown parser
   * reports as the code node's start line. It identifies the block even when
   * the message repeats the same diagram twice. */
  line: number;
  /** Info string's first word, lowercased; `""` for a fence with no language. */
  language: string;
  /** The block's body, without the fence lines and without a trailing newline. */
  content: string;
  /** No closing fence has arrived yet — the model is still streaming it. */
  isOpen: boolean;
}

/** An opening or closing fence: up to three spaces of indent, then three or
 * more backticks or tildes, then the info string. */
const FENCE_RE = /^ {0,3}(`{3,}|~{3,})[ \t]*(\S*)/;

/**
 * The fenced blocks of a markdown message, in document order.
 *
 * CommonMark closes an unterminated fence at the end of the document, so the
 * markdown parser hands a half-streamed block to the renderer as a finished
 * code block and nothing downstream can tell the two apart. Scanning the
 * source is what makes that difference visible: the last block is `isOpen`
 * while its closing fence is still to come.
 */
export const parseFencedBlocks = (markdown: string): FencedBlock[] => {
  const blocks: FencedBlock[] = [];
  let open: {
    marker: string;
    language: string;
    line: number;
    lines: string[];
  } | null = null;

  const sourceLines = markdown.split("\n");
  for (let index = 0; index < sourceLines.length; index += 1) {
    const line = sourceLines[index];
    const fence = FENCE_RE.exec(line);
    if (open) {
      // A closing fence is the same character, at least as long, and carries
      // no info string.
      const closes =
        fence !== null &&
        fence[1][0] === open.marker[0] &&
        fence[1].length >= open.marker.length &&
        fence[2] === "";
      if (closes) {
        blocks.push({
          line: open.line,
          language: open.language,
          content: open.lines.join("\n"),
          isOpen: false,
        });
        open = null;
      } else {
        open.lines.push(line);
      }
      continue;
    }
    if (fence !== null) {
      open = {
        marker: fence[1],
        language: fence[2].toLowerCase(),
        line: index + 1,
        lines: [],
      };
    }
  }

  if (open !== null) {
    blocks.push({
      line: open.line,
      language: open.language,
      content: open.lines.join("\n"),
      isOpen: true,
    });
  }
  return blocks;
};
