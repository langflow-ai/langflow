import { create } from "zustand";
import type { PlaygroundArtifactContent } from "@/types/chat";
import type { PlaygroundStoreType } from "@/types/zustand/playground";

const streamedArtifactKey = (artifactId: string, version: number) =>
  `${artifactId}@v${version}`;

export const usePlaygroundStore = create<PlaygroundStoreType>((set, get) => ({
  isPlayground: false,
  setIsPlayground: (isPlayground: boolean) => set({ isPlayground }),
  isFullscreen: false,
  toggleFullscreen: () =>
    set((state) => ({ isFullscreen: !state.isFullscreen })),
  setIsFullscreen: (isFullscreen: boolean) => set({ isFullscreen }),
  isOpen: false,
  setIsOpen: (isOpen: boolean) => set({ isOpen }),
  openArtifact: null,
  openArtifactVersion: null,
  setOpenArtifact: (artifact: PlaygroundArtifactContent) =>
    set({ openArtifact: artifact, openArtifactVersion: artifact.version }),
  setOpenArtifactVersion: (version: number) =>
    set({ openArtifactVersion: version }),
  closeArtifact: () => set({ openArtifact: null, openArtifactVersion: null }),
  streamedArtifacts: new Set<string>(),
  markArtifactStreamed: (artifactId: string, version: number) => {
    if (!artifactId) return;
    set((state) => {
      const streamedArtifacts = new Set(state.streamedArtifacts);
      streamedArtifacts.add(streamedArtifactKey(artifactId, version));
      return { streamedArtifacts };
    });
  },
  claimStreamedArtifact: (artifactId: string, version: number) => {
    const key = streamedArtifactKey(artifactId, version);
    if (!get().streamedArtifacts.has(key)) return false;
    set((state) => {
      const streamedArtifacts = new Set(state.streamedArtifacts);
      streamedArtifacts.delete(key);
      return { streamedArtifacts };
    });
    return true;
  },
  reset: () =>
    set({
      isFullscreen: false,
      isOpen: false,
      openArtifact: null,
      openArtifactVersion: null,
      streamedArtifacts: new Set<string>(),
    }),
}));
