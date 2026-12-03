import {
  PLAYGROUND_ARTIFACT_LIB_TOKEN_PREFIX,
  PLAYGROUND_ARTIFACT_LIBS,
  playgroundArtifactLibPath,
} from "./playground-artifact.constants";

/**
 * A token only counts where it is actually a source: `src="artifact-lib:x"`,
 * with or without quotes. Matching the bare token anywhere in the document
 * read an artifact's own visible text as a library request — a Mermaid node
 * labelled `Uses artifact-lib:nosuchthing` raised the "a library didn't load"
 * banner over a diagram that rendered perfectly, and a label naming a bundled
 * library had its text rewritten to a URL. An artifact documenting this very
 * feature is exactly the artifact that hits it.
 *
 * The `src=` prefix is captured so the replacement can put it back, and both
 * functions here share this expression: counting and rewriting must agree, or
 * one of them acts on something the other never saw.
 */
const TOKEN_RE = new RegExp(
  `(\\bsrc\\s*=\\s*["']?)${PLAYGROUND_ARTIFACT_LIB_TOKEN_PREFIX}([A-Za-z0-9_.-]+)`,
  "gi",
);

export interface ArtifactLibTokens {
  /** Library names the document asks for that we actually bundle. */
  known: string[];
  /** Library names the document asks for that we do not bundle. */
  unknown: string[];
}

/** The `artifact-lib:{name}` tokens a document references, split by whether
 * the library is in the manifest. */
export const extractArtifactLibTokens = (
  content: string,
): ArtifactLibTokens => {
  const known = new Set<string>();
  const unknown = new Set<string>();
  for (const match of content.matchAll(TOKEN_RE)) {
    const name = match[2];
    if (PLAYGROUND_ARTIFACT_LIBS[name]) known.add(name);
    else unknown.add(name);
  }
  return { known: [...known], unknown: [...unknown] };
};

/** Rewrites every known `artifact-lib:{name}` source to its served URL on the
 * given origin. Unknown tokens are left alone: `artifact-lib:x` is not a
 * loadable URL, so the browser makes no request for it and the in-frame
 * "library failed to load" message is what the viewer sees. */
export const replaceArtifactLibTokens = (
  content: string,
  origin: string,
): string =>
  content.replace(TOKEN_RE, (token, prefix: string, name: string) =>
    PLAYGROUND_ARTIFACT_LIBS[name]
      ? `${prefix}${origin}${playgroundArtifactLibPath(name)}`
      : token,
  );
