import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import SimplifiedCodeTabComponent from "@/components/core/codeTabsComponent";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { usePlaygroundArtifactActions } from "./hooks/use-playground-artifact-actions";
import {
  type PlaygroundArtifactPanelStatus,
  usePlaygroundArtifactPanel,
} from "./hooks/use-playground-artifact-panel";
import { PLAYGROUND_ARTIFACT_KIND_ICONS } from "./playground-artifact.constants";
import { PlaygroundArtifactPreview } from "./playground-artifact-preview";

const STATUS_MESSAGE_KEYS: Record<string, string> = {
  missing: "playgroundArtifact.missing",
  unauthorized: "playgroundArtifact.unauthorized",
  error: "playgroundArtifact.error",
};

function ArtifactSkeleton() {
  const { t } = useTranslation();
  return (
    <div
      className="flex flex-col gap-3 p-4"
      role="status"
      aria-label={t("playgroundArtifact.loading")}
      data-testid="playground-artifact-skeleton"
    >
      <Skeleton className="h-4 w-1/3" />
      <Skeleton className="h-4 w-2/3" />
      <Skeleton className="h-40 w-full" />
    </div>
  );
}

function ArtifactMessage({
  status,
}: {
  status: PlaygroundArtifactPanelStatus;
}) {
  const { t } = useTranslation();
  return (
    <p
      role="alert"
      className="p-4 text-sm text-muted-foreground [overflow-wrap:anywhere]"
    >
      {t(STATUS_MESSAGE_KEYS[status])}
    </p>
  );
}

/**
 * The artifact viewer: version stepper, Preview / Code, Copy, Download,
 * Save to Files and Close. All state comes from the panel and actions hooks.
 *
 * `hideClose` is for the dialog: a modal already draws a labelled close in the
 * same corner, and two buttons for one action is two targets to think about.
 * Docked in a column (the flow page's sliding container) the panel's own close
 * is the only one there is, so it stays on by default. Escape and the modal's
 * own X still close it either way.
 */
export function PlaygroundArtifactPanel({
  hideClose = false,
}: {
  hideClose?: boolean;
} = {}) {
  const { t } = useTranslation();
  const panel = usePlaygroundArtifactPanel();
  const artifact = panel.artifact;
  const actions = usePlaygroundArtifactActions({
    artifactKey: artifact?.artifact_key ?? "",
    kind: artifact?.kind ?? "code",
    language: panel.content?.language ?? artifact?.language ?? undefined,
    version: panel.version,
    content: panel.content?.content,
  });

  if (!panel.isOpen || !artifact) return null;

  const kind = panel.content?.kind ?? artifact.kind;
  const title = panel.content?.title ?? artifact.title;
  const body = panel.content?.content;
  // The backend sends `language: null` for a kind that has none; `??` collapses
  // that to undefined once, here, instead of at every consumer.
  const language = panel.content?.language ?? artifact.language ?? undefined;

  return (
    // `flex-1`: this section is a flex item of its column, so without it the
    // panel shrink-wraps to the width of this header's own content (~300px)
    // and leaves the rest of its column empty — which also kept the artifact
    // frame under 480px, firing every phone-width media query an artifact has.
    <section
      aria-label={t("playgroundArtifact.panelLabel")}
      data-testid="playground-artifact-panel"
      className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden border-border bg-background @[860px]/chat-panel:border-l"
    >
      <header className="flex flex-wrap items-center gap-2 border-b border-border p-3">
        <ForwardedIconComponent
          name={PLAYGROUND_ARTIFACT_KIND_ICONS[kind]}
          className="h-4 w-4 flex-shrink-0 text-muted-foreground"
          aria-hidden
        />
        <h2
          className="min-w-0 flex-1 truncate text-sm font-medium text-primary"
          title={title}
        >
          {title}
        </h2>
        <div className="flex flex-shrink-0 items-center gap-1">
          <Button
            variant="ghost"
            size="icon"
            aria-label={t("playgroundArtifact.previousVersion")}
            disabled={!panel.canGoPrevious}
            onClick={panel.goToPreviousVersion}
          >
            <ForwardedIconComponent name="ChevronLeft" className="h-4 w-4" />
          </Button>
          <span
            className="whitespace-nowrap text-xs text-muted-foreground"
            data-testid="playground-artifact-version-label"
          >
            {panel.totalVersions === null
              ? t("playgroundArtifact.version", { version: panel.version })
              : t("playgroundArtifact.stepper", {
                  version: panel.version,
                  total: panel.totalVersions,
                })}
          </span>
          <Button
            variant="ghost"
            size="icon"
            aria-label={t("playgroundArtifact.nextVersion")}
            disabled={!panel.canGoNext}
            onClick={panel.goToNextVersion}
          >
            <ForwardedIconComponent name="ChevronRight" className="h-4 w-4" />
          </Button>
          {!hideClose && (
            <Button
              variant="ghost"
              size="icon"
              aria-label={t("playgroundArtifact.close")}
              data-testid="playground-artifact-close"
              onClick={panel.close}
            >
              <ForwardedIconComponent name="X" className="h-4 w-4" />
            </Button>
          )}
        </div>
      </header>

      {panel.status === "loading" && <ArtifactSkeleton />}
      {panel.status !== "loading" && panel.status !== "ready" && (
        <ArtifactMessage status={panel.status} />
      )}

      {panel.status === "ready" && body !== undefined && (
        <Tabs
          defaultValue="preview"
          className="flex min-h-0 min-w-0 flex-1 flex-col"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3">
            <TabsList className="w-auto">
              <TabsTrigger value="preview">
                {t("playgroundArtifact.preview")}
              </TabsTrigger>
              <TabsTrigger value="code">
                {t("playgroundArtifact.code")}
              </TabsTrigger>
            </TabsList>
            <div className="flex items-center gap-1 py-1">
              <Button
                variant="ghost"
                size="icon"
                aria-label={
                  actions.isCopied
                    ? t("playgroundArtifact.copied")
                    : t("playgroundArtifact.copy")
                }
                onClick={actions.copy}
              >
                <ForwardedIconComponent
                  name={actions.isCopied ? "Check" : "Copy"}
                  className="h-4 w-4"
                />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                aria-label={t("playgroundArtifact.download")}
                onClick={actions.download}
              >
                <ForwardedIconComponent name="Download" className="h-4 w-4" />
              </Button>
              <Button
                variant="ghost"
                size="sm"
                disabled={actions.isSaving}
                onClick={actions.saveToFiles}
              >
                {actions.isSaving
                  ? t("playgroundArtifact.saving")
                  : t("playgroundArtifact.saveToFiles")}
              </Button>
            </div>
          </div>
          <TabsContent
            value="preview"
            className="m-0 min-h-0 min-w-0 flex-1 overflow-hidden"
          >
            <PlaygroundArtifactPreview
              kind={kind}
              language={language}
              title={title}
              content={body}
            />
          </TabsContent>
          {/* The syntax highlighter sets `white-space: pre` inline on its own
              <pre>, so a wrap class here never applied: a long line scrolls
              inside this box instead. Wrapping needs `wrapLongLines` on the
              shared code viewer, which other call sites depend on as is. */}
          <TabsContent
            value="code"
            className="m-0 min-h-0 min-w-0 flex-1 overflow-auto p-3"
          >
            <SimplifiedCodeTabComponent
              code={body}
              language={language ?? kind}
            />
          </TabsContent>
        </Tabs>
      )}
    </section>
  );
}
