import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import SimplifiedCodeTabComponent from "@/components/core/codeTabsComponent";
import { SanitizedMarkdown } from "@/components/core/sanitizedMarkdown";
import type { PlaygroundArtifactKind } from "@/types/chat";
import { buildArtifactSrcdoc } from "./build-artifact-srcdoc";
import { PLAYGROUND_ARTIFACT_FRAMED_KINDS } from "./playground-artifact.constants";

interface PlaygroundArtifactPreviewProps {
  kind: PlaygroundArtifactKind;
  language?: string;
  title: string;
  content: string;
}

/** The Preview tab. html, svg and mermaid render inside a sandboxed iframe
 * under the artifact CSP; markdown and code reuse the app's own renderers. */
export function PlaygroundArtifactPreview({
  kind,
  language,
  title,
  content,
}: PlaygroundArtifactPreviewProps) {
  const { t } = useTranslation();
  const libraryErrorMessage = t("playgroundArtifact.libraryFailed");
  const resourceBlockedMessage = t("playgroundArtifact.resourceBlocked");

  const srcDoc = useMemo(() => {
    if (!PLAYGROUND_ARTIFACT_FRAMED_KINDS.includes(kind)) return "";
    return buildArtifactSrcdoc({
      content,
      kind,
      origin: window.location.origin,
      libraryErrorMessage,
      resourceBlockedMessage,
    });
  }, [content, kind, libraryErrorMessage, resourceBlockedMessage]);

  if (content.trim() === "") {
    return (
      <p className="p-4 text-sm text-muted-foreground">
        {t("playgroundArtifact.empty")}
      </p>
    );
  }

  if (PLAYGROUND_ARTIFACT_FRAMED_KINDS.includes(kind)) {
    return (
      <iframe
        data-testid="playground-artifact-frame"
        title={title}
        // No allow-same-origin and no allow-modals: scripts run, nothing else.
        sandbox="allow-scripts"
        srcDoc={srcDoc}
        className="h-full w-full border-0 bg-white"
      />
    );
  }

  if (kind === "markdown") {
    return (
      <div className="h-full min-w-0 overflow-auto p-4">
        <SanitizedMarkdown chatMessage={content} isEmpty={false} />
      </div>
    );
  }

  // The highlighter sets `white-space: pre` inline on its own <pre>, so a wrap
  // class here never applied; a long line scrolls inside this box instead.
  return (
    <div className="h-full min-w-0 overflow-auto p-4">
      <SimplifiedCodeTabComponent
        code={content}
        language={language ?? "text"}
      />
    </div>
  );
}
