import type { AxiosError } from "axios";
import { useCallback, useEffect, useRef } from "react";
import {
  useGetPlaygroundArtifact,
  useGetPlaygroundArtifactVersion,
} from "@/controllers/API/queries/artifacts";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import { PLAYGROUND_ARTIFACT_CARD_ATTR } from "../playground-artifact.constants";
import type { PlaygroundArtifactVersion } from "../playground-artifact.types";

export type PlaygroundArtifactPanelStatus =
  | "loading"
  | "ready"
  | "missing"
  | "unauthorized"
  | "error";

export interface PlaygroundArtifactPanel {
  artifact: PlaygroundArtifactContent | null;
  isOpen: boolean;
  status: PlaygroundArtifactPanelStatus;
  version: number;
  /** `null` until the version list has loaded; no total may be stated then. */
  totalVersions: number | null;
  content: PlaygroundArtifactVersion | undefined;
  canGoPrevious: boolean;
  canGoNext: boolean;
  goToPreviousVersion: () => void;
  goToNextVersion: () => void;
  close: () => void;
}

const statusOf = (error: unknown): number | undefined =>
  (error as AxiosError | null)?.response?.status;

const resolveStatus = (
  isLoading: boolean,
  errors: unknown[],
): PlaygroundArtifactPanelStatus => {
  const codes = errors.filter(Boolean).map(statusOf);
  if (codes.includes(401)) return "unauthorized";
  if (codes.includes(404)) return "missing";
  if (codes.length > 0) return "error";
  return isLoading ? "loading" : "ready";
};

/**
 * Open state, selected version and fetched content for the artifact panel.
 * The panel component renders what this returns and owns no state itself.
 */
export function usePlaygroundArtifactPanel(): PlaygroundArtifactPanel {
  const artifact = usePlaygroundStore((state) => state.openArtifact);
  const selectedVersion = usePlaygroundStore(
    (state) => state.openArtifactVersion,
  );
  const setOpenArtifactVersion = usePlaygroundStore(
    (state) => state.setOpenArtifactVersion,
  );
  const closeArtifact = usePlaygroundStore((state) => state.closeArtifact);

  const artifactId = artifact?.artifact_id ?? "";
  const version = selectedVersion ?? artifact?.version ?? 1;

  const metadata = useGetPlaygroundArtifact(
    { artifactId },
    { enabled: artifactId !== "" },
  );
  const content = useGetPlaygroundArtifactVersion(
    { artifactId, version },
    { enabled: artifactId !== "" },
  );

  // The detail response carries the whole version list, so its length is the
  // total. Before it arrives the total is unknown: the card's own version is
  // not necessarily the latest, so using it would state a wrong total
  // ("v4 of 4" for v4 of 5). The panel shows the version alone until then.
  const totalVersions = metadata.data?.versions.length ?? null;

  const goToNextVersion = () => {
    if (totalVersions === null) return;
    setOpenArtifactVersion(Math.min(totalVersions, version + 1));
  };

  const close = useCallback(() => {
    const closedId = artifactId;
    closeArtifact();
    if (!closedId) return;
    // Focus returns to the card that opened the panel.
    const card = document.querySelector<HTMLElement>(
      `[${PLAYGROUND_ARTIFACT_CARD_ATTR}="${closedId}"]`,
    );
    card?.focus();
  }, [artifactId, closeArtifact]);

  // Escape closes the panel. Captured on the document because focus can sit
  // inside the artifact iframe, whose key events never reach React; stopping
  // propagation keeps the same Escape from also closing the chat panel.
  useEffect(() => {
    if (artifact === null) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      close();
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [artifact, close]);

  return {
    artifact,
    isOpen: artifact !== null,
    status: resolveStatus(metadata.isLoading || content.isLoading, [
      metadata.error,
      content.error,
    ]),
    version,
    totalVersions,
    content: content.data,
    canGoPrevious: version > 1,
    canGoNext: totalVersions !== null && version < totalVersions,
    goToPreviousVersion: () => setOpenArtifactVersion(Math.max(1, version - 1)),
    goToNextVersion,
    close,
  };
}

/**
 * Opens the panel for an artifact a run streamed into this session. Stored
 * history, a page of older history loaded on scroll, and a transcript the
 * Playground reopened mid-run all render cards that were never streamed, so
 * none of them opens anything.
 *
 * The signal comes from the build stream (`markArtifactStreamed`), not from
 * `isBuilding`: a run in flight says nothing about which card is new, so a
 * transcript mounting mid-run had every card qualify at once and the last one
 * won the panel, while a run short enough to finish before its card painted
 * had none qualify and the panel never opened.
 *
 * Fires at most once per mounted card, and the streamed entry is spent on the
 * first card that claims it, so a remount cannot reopen it.
 */
export function useAutoOpenPlaygroundArtifact(
  artifact: PlaygroundArtifactContent,
): void {
  const setOpenArtifact = usePlaygroundStore((state) => state.setOpenArtifact);
  const claimStreamedArtifact = usePlaygroundStore(
    (state) => state.claimStreamedArtifact,
  );
  const openedRef = useRef(false);

  useEffect(() => {
    if (openedRef.current || !artifact.artifact_id) return;
    if (!claimStreamedArtifact(artifact.artifact_id, artifact.version)) return;
    openedRef.current = true;
    setOpenArtifact(artifact);
  }, [artifact, claimStreamedArtifact, setOpenArtifact]);
}
