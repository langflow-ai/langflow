import { useCallback, useEffect, useMemo, useState } from "react";
import type { FlowType } from "@/types/flow";
import {
  type FlowImportFetchError,
  type FlowImportFetchResult,
  type FlowImportUrlError,
  fetchFlowFromUrl,
  parseFlowImportUrl,
} from "@/utils/flow-import-url";

export type FlowFromUrlState =
  | { status: "rejected"; error: FlowImportUrlError }
  | { status: "loading"; url: URL }
  | { status: "ready"; url: URL; flow: FlowType }
  | { status: "failed"; url: URL; error: FlowImportFetchError };

/**
 * Resolves the `url` query parameter of the import route into a flow.
 *
 * A URL the allowlist rejects is never requested.
 */
export function useFlowFromUrl(rawUrl: string | null): {
  state: FlowFromUrlState;
  retry: () => void;
} {
  const parsed = useMemo(() => parseFlowImportUrl(rawUrl), [rawUrl]);
  const href = parsed.ok ? parsed.url.href : null;
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{
    href: string;
    outcome: FlowImportFetchResult;
  } | null>(null);

  useEffect(() => {
    if (!href) return;
    const controller = new AbortController();
    setResult(null);
    fetchFlowFromUrl(new URL(href), controller.signal)
      .then((outcome) => setResult({ href, outcome }))
      // The only rejection is the abort below, which needs no state.
      .catch(() => {});
    return () => controller.abort();
  }, [href, attempt]);

  const retry = useCallback(() => setAttempt((count) => count + 1), []);

  let state: FlowFromUrlState;
  if (!parsed.ok) {
    state = { status: "rejected", error: parsed.error };
  } else if (!result || result.href !== parsed.url.href) {
    state = { status: "loading", url: parsed.url };
  } else if (result.outcome.ok) {
    state = { status: "ready", url: parsed.url, flow: result.outcome.flow };
  } else {
    state = { status: "failed", url: parsed.url, error: result.outcome.error };
  }
  return { state, retry };
}
