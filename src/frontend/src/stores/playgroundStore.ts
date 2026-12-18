import { create } from "zustand";
import type { PlaygroundStoreType } from "@/types/zustand/playground";

export const usePlaygroundStore = create<PlaygroundStoreType>((set) => ({
  isPlayground: false,
  setIsPlayground: (isPlayground: boolean) => set({ isPlayground }),
  isFullscreen: false,
  toggleFullscreen: () =>
    set((state) => ({ isFullscreen: !state.isFullscreen })),
  setIsFullscreen: (isFullscreen: boolean) => set({ isFullscreen }),
  isOpen: false,
  setIsOpen: (isOpen: boolean) => set({ isOpen }),
  runError: null,
  setRunError: (runError) => set({ runError }),
  reset: () =>
    set({
      isFullscreen: false,
      isOpen: false,
    }),
}));
