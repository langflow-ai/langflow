import { useCallback, useMemo, useRef } from "react";
import type { PlaygroundArtifactKind } from "@/types/chat";
import { parseFencedBlocks } from "../helpers/fence-parsing";
import {
  MAX_AUTO_RENDERED_FENCES,
  RENDERED_FENCE_KINDS,
} from "../sanitized-markdown.constants";

export interface RenderedFence {
  kind: PlaygroundArtifactKind;
  /** Which tab the block opens on; `code` is how the per-message cap is held. */
  defaultTab: "preview" | "code";
  /** The closing fence is still to come. The block gets its box and its
   * source, never the frame. */
  isStreaming: boolean;
}

/**
 * Answers, for one fenced block the markdown renderer is about to draw,
 * whether it renders and on which tab. `null` means "leave it a code block",
 * which is also the answer for a block with no source line (see below).
 */
export type RenderedFenceResolver = (
  language: string,
  line: number | undefined,
) => RenderedFence | null;

/**
 * The renderable fenced blocks of one message, keyed by the line its opening
 * fence sits on — the line the markdown parser reports back as the code
 * node's start.
 *
 * An open fence of a renderable language is in here too, flagged
 * `isStreaming`: the block it draws is the same box as the finished one, which
 * is what keeps the closing fence from reading as a layout jump.
 *
 * Keyed by line and not by body, so a message that repeats the same diagram
 * three times is three blocks with three answers: keying by body collapsed
 * them into one entry while the cap counted all three, and a message that
 * said one thing twice ended up showing fewer previews than one that said
 * two different things. The line is also stable across the re-render per
 * streamed token, which counting render calls would not be.
 *
 * A node with no position is left as code. That is loud rather than silent:
 * the fence tests run the real markdown pipeline, so a library change that
 * stopped reporting positions turns them red instead of shipping.
 */
export const useRenderedFences = (
  markdown: string,
  enabled: boolean,
): RenderedFenceResolver => {
  const fences = useMemo(() => {
    const resolved = new Map<number, RenderedFence & { language: string }>();
    if (!enabled) return resolved;

    let rendered = 0;
    for (const block of parseFencedBlocks(markdown)) {
      const kind = RENDERED_FENCE_KINDS[block.language];
      if (!kind) continue;
      // An open block is still arriving: its body is half a document, so it
      // gets the box and the source but no frame, and it spends nothing of the
      // cap — there is no frame yet for the cap to be about.
      if (block.isOpen) {
        resolved.set(block.line, {
          kind,
          language: block.language,
          defaultTab: "code",
          isStreaming: true,
        });
        continue;
      }
      resolved.set(block.line, {
        kind,
        language: block.language,
        defaultTab: rendered < MAX_AUTO_RENDERED_FENCES ? "preview" : "code",
        isStreaming: false,
      });
      rendered += 1;
    }
    return resolved;
  }, [markdown, enabled]);

  // Read through a ref so the resolver keeps one identity for the life of the
  // message. Its caller puts it in react-markdown's `components` map, and a
  // new function there is a new component type for every mapped node: React
  // unmounts and remounts them, which rebuilt a finished diagram's iframe on
  // every streamed token. Assigned during render, not in an effect, so the
  // first render after a token already answers from the new map.
  const fencesRef = useRef(fences);
  fencesRef.current = fences;

  return useCallback((language, line) => {
    if (line === undefined) return null;
    const fence = fencesRef.current.get(line);
    // The language has to agree: if the two ways of finding a block ever
    // disagree, printing the source is the safe disagreement.
    if (!fence || fence.language !== language.toLowerCase()) return null;
    return {
      kind: fence.kind,
      defaultTab: fence.defaultTab,
      isStreaming: fence.isStreaming,
    };
  }, []);
};
