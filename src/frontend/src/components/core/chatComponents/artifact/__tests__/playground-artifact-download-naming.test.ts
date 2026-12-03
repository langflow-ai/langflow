import type { PlaygroundArtifactKind } from "@/types/chat";
import {
  PLAYGROUND_ARTIFACT_FRAMED_KINDS,
  PLAYGROUND_ARTIFACT_KIND_MIME,
  playgroundArtifactExtension,
} from "../playground-artifact.constants";

/**
 * The download is not always the artifact's own content: a framed kind is
 * wrapped into a complete HTML document (libraries inlined) before it is
 * written, so its name and type have to describe the document, not the source
 * form. These assertions are the invariant, so the two maps cannot drift from
 * `PLAYGROUND_ARTIFACT_FRAMED_KINDS` again.
 */
describe("artifact download naming", () => {
  it.each(PLAYGROUND_ARTIFACT_FRAMED_KINDS)(
    "names a wrapped %s artifact as an HTML document",
    (kind) => {
      expect(playgroundArtifactExtension(kind)).toBe("html");
      expect(PLAYGROUND_ARTIFACT_KIND_MIME[kind]).toBe("text/html");
    },
  );

  it("does not label a mermaid download as diagram source it no longer is", () => {
    expect(playgroundArtifactExtension("mermaid")).not.toBe("mmd");
    expect(PLAYGROUND_ARTIFACT_KIND_MIME.mermaid).not.toBe("text/plain");
  });

  it("does not label a wrapped svg download as an image", () => {
    expect(playgroundArtifactExtension("svg")).not.toBe("svg");
    expect(PLAYGROUND_ARTIFACT_KIND_MIME.svg).not.toBe("image/svg+xml");
  });

  const unframed: PlaygroundArtifactKind[] = ["markdown", "code"];

  it.each(unframed)("leaves an unwrapped %s artifact as itself", (kind) => {
    expect(playgroundArtifactExtension(kind)).not.toBe("html");
    expect(PLAYGROUND_ARTIFACT_KIND_MIME[kind]).not.toBe("text/html");
  });

  it("keeps markdown as .md and text/markdown", () => {
    expect(playgroundArtifactExtension("markdown")).toBe("md");
    expect(PLAYGROUND_ARTIFACT_KIND_MIME.markdown).toBe("text/markdown");
  });

  it("still lets a code artifact's language choose its extension", () => {
    expect(playgroundArtifactExtension("code", "python")).toBe("py");
    expect(playgroundArtifactExtension("code", "TypeScript")).toBe("ts");
    expect(playgroundArtifactExtension("code", "brainfuck")).toBe("txt");
    expect(playgroundArtifactExtension("code")).toBe("txt");
    expect(PLAYGROUND_ARTIFACT_KIND_MIME.code).toBe("text/plain");
  });

  it("gives every kind an extension and a MIME type", () => {
    const kinds: PlaygroundArtifactKind[] = [
      "html",
      "svg",
      "mermaid",
      "markdown",
      "code",
    ];
    for (const kind of kinds) {
      expect(playgroundArtifactExtension(kind)).toMatch(/^[a-z]+$/);
      expect(PLAYGROUND_ARTIFACT_KIND_MIME[kind]).toMatch(/^[a-z]+\/[\w.+-]+$/);
    }
  });
});
