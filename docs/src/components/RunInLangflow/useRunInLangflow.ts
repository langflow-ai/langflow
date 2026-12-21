import { useCallback, useRef, useState } from "react";
import {
  buildImportLink,
  probeLangflow,
  supportsImportByLink,
} from "@site/src/utils/langflow-local";

export type RunInLangflowState =
  | { phase: "idle" }
  | { phase: "checking" }
  | {
      phase: "running";
      baseUrl: string;
      version: string;
      /** Set when this Langflow imports by link; the file isn't downloaded then. */
      importUrl: string | null;
    }
  | { phase: "unreachable"; baseUrl: string };

function downloadFile(url: string, fileName: string): void {
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  document.body.appendChild(link);
  link.click();
  link.remove();
}

interface FlowSource {
  /** Address of the flow on the site being read; used for the download. */
  flowUrl: string;
  /** Address of the flow on the published site; Langflow downloads from it. */
  publicFlowUrl: string;
  fileName: string;
}

/**
 * Hands a flow over to the reader's local Langflow.
 *
 * The probe runs only when `run` is called, never on mount: a public page
 * that calls localhost makes Chrome ask for local network access, and that
 * prompt belongs next to the click that caused it.
 *
 * A Langflow that imports by link gets the link in a new tab, where the
 * reader confirms the import. An older one gets the file as a download, and
 * only once it has answered, so a reader without Langflow gets guidance, not
 * a file with nowhere to go.
 */
export function useRunInLangflow({ flowUrl, publicFlowUrl, fileName }: FlowSource) {
  const [state, setState] = useState<RunInLangflowState>({ phase: "idle" });
  const isChecking = useRef(false);

  const run = useCallback(async () => {
    if (isChecking.current) return;
    isChecking.current = true;
    setState({ phase: "checking" });

    try {
      const probe = await probeLangflow();
      if (probe.status !== "running") {
        setState({ phase: "unreachable", baseUrl: probe.baseUrl });
        return;
      }
      const importUrl = supportsImportByLink(probe.version)
        ? buildImportLink(probe.baseUrl, publicFlowUrl)
        : null;
      if (importUrl) {
        window.open(importUrl, "_blank", "noopener,noreferrer");
      } else {
        downloadFile(flowUrl, fileName);
      }
      setState({ phase: "running", baseUrl: probe.baseUrl, version: probe.version, importUrl });
    } finally {
      isChecking.current = false;
    }
  }, [flowUrl, publicFlowUrl, fileName]);

  return { state, run };
}
