import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import SimplifiedCodeTabComponent from "@/components/core/codeTabsComponent";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import BaseModal from "@/modals/baseModal";
import type { PlaygroundArtifactKind } from "@/types/chat";
import { cn } from "@/utils/utils";
import { buildArtifactSrcdoc } from "./build-artifact-srcdoc";

/** The frame needs a viewport of its own: arbitrary model-written markup
 * declaring a 4000px body would otherwise push the whole transcript down. */
const FRAME_HEIGHT_CLASS = "h-[22rem]";

/** Source sizes to its content and only then scrolls. A two-line diagram on
 * the Code tab is two lines tall, not a 352px box with 200px of nothing in
 * it, which is what a reply with several short fences is made of. */
const CODE_MAX_HEIGHT_CLASS = "max-h-[22rem]";

interface InlineArtifactBlockProps {
  /** A framed kind only: `html`, `svg` or `mermaid`. */
  kind: PlaygroundArtifactKind;
  /** The fence's language, for the Code tab's highlighting. */
  language: string;
  content: string;
  /** `code` for a block past the per-message frame cap: same affordance, the
   * frame mounts when the reader picks Preview. */
  defaultTab: "preview" | "code";
  /** The closing fence has not arrived yet: same box, source inside, Preview
   * not yet available. */
  isStreaming?: boolean;
}

/**
 * A ```mermaid / ```svg / ```html block of a chat message, rendered where it
 * was written. Same sandboxed frame, CSP and bundled libraries as the
 * artifact panel; nothing here is stored, keyed or versioned — that stays the
 * Chat Artifact component's job.
 *
 * The box is the same box from the first token of a renderable fence to the
 * finished diagram: while the block streams it holds the source on the Code
 * tab with Preview disabled, and the closing fence switches tabs inside a
 * container that never moved. The alternative — a bare code block that is
 * replaced by a bordered, fixed-height box — changed the height and the chrome
 * at once, and read as a layout jump rather than as the thing finishing.
 */
export function InlineArtifactBlock({
  kind,
  language,
  content,
  defaultTab,
  isStreaming = false,
}: InlineArtifactBlockProps) {
  const { t } = useTranslation();
  const [isExpanded, setIsExpanded] = useState(false);
  const [tab, setTab] = useState<"preview" | "code">(
    isStreaming ? "code" : defaultTab,
  );
  const kindLabel = t(`playgroundArtifact.kind.${kind}`);
  const libraryErrorMessage = t("playgroundArtifact.libraryFailed");
  const resourceBlockedMessage = t("playgroundArtifact.resourceBlocked");

  // The closing fence arrived: take the tab the cap granted this block. Only
  // that transition moves the tab, so a reader who picked Code on a finished
  // block keeps it.
  useEffect(() => {
    if (!isStreaming) setTab(defaultTab);
  }, [isStreaming, defaultTab]);

  const srcDoc = useMemo(
    () =>
      isStreaming
        ? ""
        : buildArtifactSrcdoc({
            content,
            kind,
            origin: window.location.origin,
            libraryErrorMessage,
            resourceBlockedMessage,
          }),
    [content, kind, isStreaming, libraryErrorMessage, resourceBlockedMessage],
  );

  // One instance, placed either in the transcript or in the dialog: two would
  // be two frames, two library parses and two copies of any animation.
  const body = (
    <Tabs
      value={tab}
      onValueChange={(value) => setTab(value as "preview" | "code")}
      className="flex h-full min-h-0 min-w-0 flex-1 flex-col"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-2">
        <TabsList className="w-auto">
          <TabsTrigger value="preview" disabled={isStreaming}>
            {t("playgroundArtifact.preview")}
          </TabsTrigger>
          <TabsTrigger value="code">{t("playgroundArtifact.code")}</TabsTrigger>
        </TabsList>
        {!isExpanded && (
          <Button
            variant="ghost"
            size="icon"
            aria-label={t("playgroundArtifact.expand")}
            data-testid="inline-artifact-expand"
            disabled={isStreaming}
            onClick={() => setIsExpanded(true)}
          >
            <ForwardedIconComponent name="Maximize2" className="h-4 w-4" />
          </Button>
        )}
      </div>
      <TabsContent
        value="preview"
        className={cn(
          "m-0 min-h-0 min-w-0 overflow-hidden",
          isExpanded ? "flex-1" : FRAME_HEIGHT_CLASS,
        )}
      >
        <iframe
          data-testid="inline-artifact-frame"
          title={kindLabel}
          // No allow-same-origin and no allow-modals: scripts run, nothing else.
          sandbox="allow-scripts"
          srcDoc={srcDoc}
          className="h-full w-full border-0 bg-white"
        />
      </TabsContent>
      {/* The highlighter sets `white-space: pre` inline on its own <pre>, so a
          wrap class here never applies; a long line scrolls inside this box. */}
      <TabsContent
        value="code"
        className={cn(
          "m-0 min-h-0 min-w-0 overflow-auto p-2",
          isExpanded ? "flex-1" : CODE_MAX_HEIGHT_CLASS,
        )}
      >
        <SimplifiedCodeTabComponent
          code={content}
          language={language || kind}
        />
      </TabsContent>
    </Tabs>
  );

  return (
    <>
      {/* While the dialog holds the body the box keeps the height the frame
          had, so closing the dialog does not land the reader somewhere else in
          the chat. */}
      <div
        data-testid="inline-artifact-block"
        className={cn(
          "my-2 flex w-full min-w-0 max-w-full flex-col overflow-hidden rounded-lg border border-border bg-background animate-in fade-in-50",
          isExpanded && FRAME_HEIGHT_CLASS,
        )}
      >
        {!isExpanded && body}
      </div>
      {isExpanded && (
        <BaseModal
          open
          setOpen={(open) => {
            if (!open) setIsExpanded(false);
          }}
          size="large"
          ariaLabel={kindLabel}
        >
          <BaseModal.Content overflowHidden className="min-w-0 p-0">
            {body}
          </BaseModal.Content>
        </BaseModal>
      )}
    </>
  );
}
