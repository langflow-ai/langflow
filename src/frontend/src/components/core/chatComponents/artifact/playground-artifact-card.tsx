import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import useFlowStore from "@/stores/flowStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import { cn } from "@/utils/utils";
import { useAutoOpenPlaygroundArtifact } from "./hooks/use-playground-artifact-panel";
import { useSyncPlaygroundArtifactVersions } from "./hooks/use-sync-playground-artifact-versions";
import {
  PLAYGROUND_ARTIFACT_CARD_ATTR,
  PLAYGROUND_ARTIFACT_KIND_ICONS,
} from "./playground-artifact.constants";

/** The artifact card in the chat transcript. Clicking it opens the panel at
 * the version the card names. */
export function PlaygroundArtifactCard({
  content,
}: {
  content: PlaygroundArtifactContent;
}) {
  const { t } = useTranslation();
  const setOpenArtifact = usePlaygroundStore((state) => state.setOpenArtifact);
  const isBuilding = useFlowStore((state) => state.isBuilding);
  useAutoOpenPlaygroundArtifact(content);
  useSyncPlaygroundArtifactVersions(content);

  // The producing tool emits the reference before the artifact exists, so it
  // carries no id yet. Only treat that as "creating" while a run is in flight;
  // a reloaded history must never show a permanent spinner.
  const isCreating = isBuilding && !content.artifact_id;
  const title = content.title;

  return (
    <button
      type="button"
      {...{ [PLAYGROUND_ARTIFACT_CARD_ATTR]: content.artifact_id }}
      data-testid="playground-artifact-card"
      disabled={isCreating}
      aria-label={t("playgroundArtifact.openCard", { title })}
      onClick={() => setOpenArtifact(content)}
      className={cn(
        "flex w-full max-w-md items-center gap-3 rounded-lg border border-border bg-background p-3 text-left",
        "transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        isCreating && "cursor-default hover:bg-background",
      )}
    >
      <span
        className={cn(
          "flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-md bg-muted",
          isCreating && "animate-pulse",
        )}
      >
        <ForwardedIconComponent
          name={PLAYGROUND_ARTIFACT_KIND_ICONS[content.kind]}
          className="h-4 w-4 text-muted-foreground"
          aria-hidden
        />
      </span>
      {/* min-w-0 keeps a long unbroken title inside the card instead of
          stretching it past the chat column. */}
      <span className="flex min-w-0 flex-1 flex-col">
        <span
          className="truncate text-sm font-medium text-primary"
          title={title}
        >
          {isCreating ? t("playgroundArtifact.creating", { title }) : title}
        </span>
        <span className="truncate text-xs text-muted-foreground">
          {t(`playgroundArtifact.kind.${content.kind}`)}
          {!isCreating && (
            <>
              {" · "}
              {t("playgroundArtifact.version", { version: content.version })}
            </>
          )}
        </span>
      </span>
      {!isCreating && (
        <ForwardedIconComponent
          name="ChevronRight"
          className="h-4 w-4 flex-shrink-0 text-muted-foreground"
          aria-hidden
        />
      )}
    </button>
  );
}
