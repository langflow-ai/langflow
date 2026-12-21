import {
  LANGFLOW_IMPORT_MIN_VERSION,
  LANGFLOW_IMPORT_PATH,
} from "./constants.js";

/** @returns {[number, number, number] | null} */
function parseVersion(version) {
  const match = /^(\d+)\.(\d+)\.(\d+)/.exec(version ?? "");
  return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : null;
}

/**
 * Tells whether a Langflow of this version can import a flow from a link.
 *
 * A pre-release counts as its release, so a nightly of the first supporting
 * version qualifies. A version that can't be read doesn't.
 *
 * @param {string} version Version reported by `probeLangflow`.
 * @param {string} [minVersion]
 * @returns {boolean}
 */
export function supportsImportByLink(
  version,
  minVersion = LANGFLOW_IMPORT_MIN_VERSION,
) {
  const current = parseVersion(version);
  const minimum = parseVersion(minVersion);
  if (!current || !minimum) return false;

  for (let part = 0; part < minimum.length; part += 1) {
    if (current[part] !== minimum[part]) return current[part] > minimum[part];
  }
  return true;
}

/**
 * Builds the link that asks a Langflow instance to import a flow.
 *
 * Langflow downloads the flow itself, so `flowUrl` must be the address the
 * file has on the published site, not on a preview or a local build.
 *
 * @param {string} baseUrl Address of the Langflow instance.
 * @param {string} flowUrl Absolute, public URL of the flow JSON.
 * @returns {string}
 */
export function buildImportLink(baseUrl, flowUrl) {
  const link = new URL(LANGFLOW_IMPORT_PATH, baseUrl);
  link.searchParams.set("url", flowUrl);
  return link.href;
}
