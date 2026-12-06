import {
  extractArtifactLibTokens,
  replaceArtifactLibTokens,
} from "./artifact-lib-tokens";
import {
  PLAYGROUND_ARTIFACT_LIB_TOKEN_PREFIX,
  playgroundArtifactLibPath,
} from "./playground-artifact.constants";

/** Fetches one library file as text. Injected in tests. */
export type ArtifactLibFetcher = (url: string) => Promise<string>;

const fetchLibText: ArtifactLibFetcher = async (url) => {
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`Artifact library request failed: ${response.status}`);
  }
  return response.text();
};

/** A library source embedded inline must not be able to close the `<script>`
 * element that carries it. */
const escapeScriptBody = (source: string): string =>
  source.replace(/<\/script/gi, "<\\/script");

const scriptTagRe = (name: string): RegExp =>
  new RegExp(
    `<script\\b[^>]*\\bsrc\\s*=\\s*["']${PLAYGROUND_ARTIFACT_LIB_TOKEN_PREFIX}${name}["'][^>]*>\\s*</script>`,
    "gi",
  );

/**
 * Replaces every bundled-library `<script src>` with the library source
 * inline, so a downloaded artifact opens from the filesystem with no network.
 * Throws when a library cannot be fetched or is not one we bundle — the caller
 * surfaces that instead of handing the user a file that renders blank.
 */
export const inlineArtifactLibs = async (
  doc: string,
  origin: string,
  fetcher: ArtifactLibFetcher = fetchLibText,
): Promise<string> => {
  const { known, unknown } = extractArtifactLibTokens(doc);
  if (unknown.length > 0) {
    throw new Error(`Unknown artifact library: ${unknown.join(", ")}`);
  }
  if (known.length === 0) return doc;

  const sources = await Promise.all(
    known.map((name) => fetcher(`${origin}${playgroundArtifactLibPath(name)}`)),
  );

  const inlined = known.reduce(
    (acc, name, index) =>
      acc.replace(
        scriptTagRe(name),
        () => `<script>${escapeScriptBody(sources[index])}</script>`,
      ),
    doc,
  );
  // A source this file's stricter `<script …></script>` shape did not match —
  // a self-closing tag, say — still has to become a real URL.
  return replaceArtifactLibTokens(inlined, origin);
};
