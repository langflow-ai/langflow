import type { PlaygroundArtifactContent } from "@/types/chat";

export type PlaygroundStoreType = {
  isPlayground: boolean;
  setIsPlayground: (isPlayground: boolean) => void;
  isFullscreen: boolean;
  toggleFullscreen: () => void;
  setIsFullscreen: (isFullscreen: boolean) => void;
  isOpen: boolean;
  setIsOpen: (isOpen: boolean) => void;
  /** The artifact whose panel is open beside the chat, or null when none is.
   * Lives here, not in props, so the chat card and the layout that hosts the
   * panel do not have to be wired through every level between them. */
  openArtifact: PlaygroundArtifactContent | null;
  /** Version selected in the open panel; seeded from the card that opened it. */
  openArtifactVersion: number | null;
  setOpenArtifact: (artifact: PlaygroundArtifactContent) => void;
  setOpenArtifactVersion: (version: number) => void;
  closeArtifact: () => void;
  /** Artifacts a run streamed into this session, one entry per version. A card
   * read back from stored or paged history is never in here, which is what
   * tells a newly produced artifact apart from the transcript's history.
   * Entries live no longer than the open flow: `setCurrentFlow` drops them on
   * a flow change, so leaving and returning cannot hand one to a history
   * card. */
  streamedArtifacts: Set<string>;
  markArtifactStreamed: (artifactId: string, version: number) => void;
  /** True for the first caller only; the entry is spent on that call, so the
   * artifact opens the panel once and never again on a later remount. */
  claimStreamedArtifact: (artifactId: string, version: number) => boolean;
  reset: () => void;
};
