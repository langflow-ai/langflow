import React from "react";
import Link from "@docusaurus/Link";
import useBaseUrl from "@docusaurus/useBaseUrl";
import useDocusaurusContext from "@docusaurus/useDocusaurusContext";
import { Download, ExternalLink, Play } from "lucide-react";
import styles from "./styles.module.css";
import { useRunInLangflow } from "./useRunInLangflow";

interface RunInLangflowProps {
  /** Path of the flow JSON under `docs/static`, such as `/files/My_Flow.json`. */
  source: string;
}

const host = (baseUrl: string) => new URL(baseUrl).host;

export default function RunInLangflow({ source }: RunInLangflowProps): JSX.Element {
  const flowUrl = useBaseUrl(source);
  const fileName = source.split("/").pop() ?? source;
  const { siteConfig } = useDocusaurusContext();
  const publicFlowUrl = new URL(flowUrl, siteConfig.url).href;
  const { state, run } = useRunInLangflow({ flowUrl, publicFlowUrl, fileName });
  const isChecking = state.phase === "checking";

  return (
    <div className={styles.root} data-run-in-langflow={state.phase}>
      <div className={styles.actions}>
        <button
          type="button"
          className="button button--primary button--sm"
          onClick={run}
          disabled={isChecking}
        >
          <Play size={14} strokeWidth={2} aria-hidden="true" className={styles.icon} />
          {isChecking
            ? "Checking for Langflow…"
            : state.phase === "unreachable"
              ? "Try again"
              : "Run in Langflow"}
        </button>
        <a className={styles.download} href={flowUrl} download={fileName}>
          <Download size={14} strokeWidth={2} aria-hidden="true" className={styles.icon} />
          Download flow
        </a>
      </div>

      <div className={styles.status} role="status">
        {state.phase === "running" && state.importUrl && (
          <>
            <p>
              Langflow {state.version} is running on <code>{host(state.baseUrl)}</code>. Confirm the import
              in the Langflow tab that opened.
            </p>
            <p>
              If no tab opened,{" "}
              <a href={state.importUrl} target="_blank" rel="noopener noreferrer">
                open the import page
                <ExternalLink size={12} strokeWidth={2} aria-hidden="true" className={styles.external} />
              </a>
              .
            </p>
          </>
        )}
        {state.phase === "running" && !state.importUrl && (
          <>
            <p>
              Langflow {state.version} is running on <code>{host(state.baseUrl)}</code>, and{" "}
              <code>{fileName}</code> was downloaded.
            </p>
            <p>
              <a href={state.baseUrl} target="_blank" rel="noopener noreferrer">
                Open Langflow
                <ExternalLink size={12} strokeWidth={2} aria-hidden="true" className={styles.external} />
              </a>
              , and then drag the file into the Langflow window to import the flow.
            </p>
          </>
        )}
        {state.phase === "unreachable" && (
          <>
            <p>
              Langflow didn't answer on <code>{host(state.baseUrl)}</code>. Start Langflow or Langflow Desktop,
              and then try again.
            </p>
            <p>
              If Langflow uses another port, or your browser blocked the request, download the flow and{" "}
              <Link to="/concepts-flows-import">import it</Link>.
            </p>
          </>
        )}
      </div>
    </div>
  );
}
