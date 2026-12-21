import type { FlowType } from "@/types/flow";

/**
 * Origins a flow may be imported from through the `/import?url=` route.
 *
 * The route is reachable from a link on any website, so the list is closed:
 * a link can only make Langflow read a file that Langflow's own sites publish.
 */
export const TRUSTED_FLOW_IMPORT_ORIGINS: readonly string[] = [
  "https://docs.langflow.org",
  "https://www.langflow.org",
  "https://langflow.org",
];

export const FLOW_IMPORT_MAX_BYTES = 10 * 1024 * 1024;

export type FlowImportUrlError = "missing" | "malformed" | "untrusted";

export type FlowImportUrlResult =
  | { ok: true; url: URL }
  | { ok: false; error: FlowImportUrlError };

export type FlowImportFetchError = "unreachable" | "tooLarge" | "invalid";

export type FlowImportFetchResult =
  | { ok: true; flow: FlowType }
  | { ok: false; error: FlowImportFetchError };

export function parseFlowImportUrl(
  raw: string | null | undefined,
): FlowImportUrlResult {
  const value = raw?.trim();
  if (!value) return { ok: false, error: "missing" };

  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return { ok: false, error: "malformed" };
  }
  // `https://docs.langflow.org@evil.example/` has a trusted-looking prefix and
  // an untrusted host; the origin check below already rejects it, and a URL
  // that carries credentials has no reason to be accepted at all.
  if (url.username || url.password) return { ok: false, error: "malformed" };
  if (!TRUSTED_FLOW_IMPORT_ORIGINS.includes(url.origin)) {
    return { ok: false, error: "untrusted" };
  }
  return { ok: true, url };
}

function isFlow(value: unknown): value is FlowType {
  if (typeof value !== "object" || value === null) return false;
  const flow = value as Partial<FlowType>;
  return (
    flow.is_component !== true &&
    typeof flow.data === "object" &&
    flow.data !== null &&
    Array.isArray(flow.data.nodes) &&
    Array.isArray(flow.data.edges)
  );
}

/**
 * Downloads a flow from a URL that `parseFlowImportUrl` accepted.
 *
 * The request carries no cookies and no referrer, and a redirect fails it:
 * a redirect would let a trusted origin hand the request to an untrusted one.
 * Rejects only when `signal` aborts the request.
 */
export async function fetchFlowFromUrl(
  url: URL,
  signal?: AbortSignal,
): Promise<FlowImportFetchResult> {
  let text: string;
  try {
    const response = await fetch(url.href, {
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
      signal,
    });
    if (!response.ok) return { ok: false, error: "unreachable" };
    if (
      Number(response.headers.get("content-length")) > FLOW_IMPORT_MAX_BYTES
    ) {
      return { ok: false, error: "tooLarge" };
    }
    text = await response.text();
  } catch (error) {
    if (signal?.aborted) throw error;
    return { ok: false, error: "unreachable" };
  }
  if (text.length > FLOW_IMPORT_MAX_BYTES) {
    return { ok: false, error: "tooLarge" };
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, error: "invalid" };
  }
  return isFlow(parsed)
    ? { ok: true, flow: parsed }
    : { ok: false, error: "invalid" };
}
