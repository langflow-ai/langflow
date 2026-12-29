import {
  LANGFLOW_LOCAL_BASE_URL,
  LANGFLOW_PROBE_TIMEOUT_MS,
  LANGFLOW_VERSION_PATH,
} from "./constants.js";

/**
 * @typedef {{ status: "running", baseUrl: string, version: string }
 *   | { status: "unreachable", baseUrl: string }} ProbeResult
 */

/**
 * Asks whether a Langflow instance answers at `baseUrl`.
 *
 * The docs are served from another origin and Langflow hands its session out
 * only as cookies, so this page can never act as the signed-in user. The probe
 * reads the one public route and nothing else.
 *
 * Never throws. A network error, a timeout, a request the browser blocked and
 * a reply that is not Langflow's all resolve to "unreachable": the caller
 * cannot tell them apart and offers the same way out for each.
 *
 * @param {{ baseUrl?: string, timeoutMs?: number, fetchImpl?: typeof fetch }} [options]
 * @returns {Promise<ProbeResult>}
 */
export async function probeLangflow({
  baseUrl = LANGFLOW_LOCAL_BASE_URL,
  timeoutMs = LANGFLOW_PROBE_TIMEOUT_MS,
  fetchImpl = fetch,
} = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await fetchImpl(`${baseUrl}${LANGFLOW_VERSION_PATH}`, {
      // No cookies: the request must look the same whether or not the reader
      // is signed in to the local instance.
      credentials: "omit",
      signal: controller.signal,
    });
    if (!response.ok) return { status: "unreachable", baseUrl };

    const body = await response.json();
    const version = body?.version;
    if (typeof version !== "string" || version === "") {
      return { status: "unreachable", baseUrl };
    }
    return { status: "running", baseUrl, version };
  } catch {
    return { status: "unreachable", baseUrl };
  } finally {
    clearTimeout(timeout);
  }
}
