import { BASENAME } from "@/customization/config-constants";
import type { PlaygroundArtifactKind } from "@/types/chat";
import {
  PLAYGROUND_ARTIFACT_LIBS,
  PLAYGROUND_ARTIFACT_LIBS_PATH,
} from "./playground-artifact-libs.manifest";

export {
  PLAYGROUND_ARTIFACT_LIB_TOKEN_PREFIX,
  PLAYGROUND_ARTIFACT_LIBS,
  PLAYGROUND_ARTIFACT_LIBS_PATH,
  type PlaygroundArtifactLib,
} from "./playground-artifact-libs.manifest";

/** Marks a chat artifact card with its artifact id, so closing the panel can
 * return focus to the card that opened it without passing DOM nodes around. */
export const PLAYGROUND_ARTIFACT_CARD_ATTR = "data-playground-artifact-card";

/** Served URL of one library file, relative to the page origin. */
export const playgroundArtifactLibPath = (name: string): string => {
  const lib = PLAYGROUND_ARTIFACT_LIBS[name];
  if (!lib) return "";
  const fileName = lib.file.split("/").pop() ?? lib.file;
  return `${BASENAME}${PLAYGROUND_ARTIFACT_LIBS_PATH}/${name}/${lib.version}/${fileName}`;
};

/**
 * Content Security Policy for the artifact iframe, proven in Chromium against
 * a Chart.js chart and a Mermaid flowchart (see the PR description):
 *
 * - `script-src 'unsafe-inline' <libs path>` — an artifact's own bootstrap is
 *   an inline script, and the only loadable script source is the bundled
 *   library directory. The path suffix matters: it keeps an artifact from
 *   pulling any other script off this origin.
 * - `style-src 'unsafe-inline'` — Mermaid injects a `<style>` element at
 *   render time; without it the diagram renders unstyled and mis-sized.
 * - `img-src data: blob:` — inline images only; makes no network request.
 * - everything else falls through `default-src 'none'`, so `fetch`, remote
 *   images and remote scripts are blocked before a request is sent.
 *
 * `font-src` is deliberately absent, and that is a product decision, not a
 * library one: this policy governs arbitrary model-authored HTML, and a Google
 * Fonts `<link>` or an `@font-face` is one of the commonest things a model
 * writes. Both are blocked before a request is sent, so such an artifact
 * renders in the system font instead of the one it asked for. Opening
 * `font-src` would let an artifact reach a third party and announce that the
 * user opened it; keeping it closed costs typography only. The frame's
 * `securitypolicyviolation` guard tells the user when this bites.
 */
export const playgroundArtifactCsp = (origin: string): string =>
  [
    "default-src 'none'",
    `script-src 'unsafe-inline' ${origin}${BASENAME}${PLAYGROUND_ARTIFACT_LIBS_PATH}/`,
    "style-src 'unsafe-inline'",
    "img-src data: blob:",
    "base-uri 'none'",
    "form-action 'none'",
  ].join("; ");

/** Kinds rendered inside the sandboxed iframe. */
export const PLAYGROUND_ARTIFACT_FRAMED_KINDS: readonly PlaygroundArtifactKind[] =
  ["html", "svg", "mermaid"];

/** Lucide icon per kind, for the chat card and the panel header. */
export const PLAYGROUND_ARTIFACT_KIND_ICONS: Record<
  PlaygroundArtifactKind,
  string
> = {
  html: "Globe",
  svg: "Image",
  mermaid: "Workflow",
  markdown: "FileText",
  code: "FileCode",
};

/** MIME type and extension of a download that is a wrapped HTML document. */
const PLAYGROUND_ARTIFACT_DOCUMENT_MIME = "text/html";
const PLAYGROUND_ARTIFACT_DOCUMENT_EXTENSION = "html";

/**
 * MIME type used for the downloaded / saved file — which is not always the
 * MIME type of the artifact's own content.
 *
 * Every framed kind is wrapped into a complete `<!doctype html>` document
 * (with its libraries inlined) before it is written, so the file on disk is an
 * HTML document whatever the kind was: an svg artifact saved as
 * `image/svg+xml` would be a file most viewers refuse to open, and a mermaid
 * one saved as `text/plain` would claim to be diagram source it does not
 * contain. The unframed kinds are written as their own content and keep their
 * own type.
 */
export const PLAYGROUND_ARTIFACT_KIND_MIME: Record<
  PlaygroundArtifactKind,
  string
> = {
  html: PLAYGROUND_ARTIFACT_DOCUMENT_MIME,
  svg: PLAYGROUND_ARTIFACT_DOCUMENT_MIME,
  mermaid: PLAYGROUND_ARTIFACT_DOCUMENT_MIME,
  markdown: "text/markdown",
  code: "text/plain",
};

const CODE_EXTENSIONS: Record<string, string> = {
  bash: "sh",
  css: "css",
  html: "html",
  java: "java",
  javascript: "js",
  json: "json",
  jsx: "jsx",
  markdown: "md",
  python: "py",
  shell: "sh",
  sql: "sql",
  tsx: "tsx",
  typescript: "ts",
  yaml: "yaml",
};

/**
 * Extension of the downloaded / saved file. Every framed kind is written as a
 * wrapped HTML document, so it is `.html` and not the extension of its source
 * form: `.mmd` on an HTML document is a name that lies about the bytes, and
 * the operating system hands it to the wrong application.
 */
const KIND_EXTENSIONS: Record<PlaygroundArtifactKind, string> = {
  html: PLAYGROUND_ARTIFACT_DOCUMENT_EXTENSION,
  svg: PLAYGROUND_ARTIFACT_DOCUMENT_EXTENSION,
  mermaid: PLAYGROUND_ARTIFACT_DOCUMENT_EXTENSION,
  markdown: "md",
  code: "txt",
};

/** The language decides it for a code artifact, the kind decides the rest. */
export const playgroundArtifactExtension = (
  kind: PlaygroundArtifactKind,
  language?: string,
): string => {
  if (kind === "code" && language) {
    return CODE_EXTENSIONS[language.toLowerCase()] ?? "txt";
  }
  return KIND_EXTENSIONS[kind];
};
