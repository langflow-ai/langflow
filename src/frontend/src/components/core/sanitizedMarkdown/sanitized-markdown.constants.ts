import type { PlaygroundArtifactKind } from "@/types/chat";

/**
 * Fence languages the chat renders instead of printing as source, mapped to
 * the artifact kind that renders them. The kinds are the artifact kinds on
 * purpose: the frame, the CSP and the bundled libraries are the artifact
 * panel's, and this is a second entry point to them, not a second renderer.
 *
 * `html` is the ambiguous one — a model may be writing a page or showing
 * markup the user asked about — so it keeps the Code tab one click away
 * rather than being left out.
 */
export const RENDERED_FENCE_KINDS: Record<string, PlaygroundArtifactKind> = {
  mermaid: "mermaid",
  svg: "svg",
  html: "html",
};

/**
 * Frames rendered up front in one message. Each frame is a document that
 * parses its own copy of a bundled library (Mermaid is ~3MB), so a reply with
 * six diagrams would be six parses before the user looked at any of them.
 * Beyond this count a block opens on its Code tab and renders when the reader
 * picks Preview — Radix mounts the inactive tab's content only then, so the
 * frame genuinely does not exist until it is asked for.
 */
export const MAX_AUTO_RENDERED_FENCES = 2;
