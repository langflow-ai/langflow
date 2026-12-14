import { createContext, useContext } from "react";
import type { StoreApi } from "zustand";
import type { FlowStoreType } from "@/types/zustand/flow";

export const VersionCanvasContext =
  createContext<StoreApi<FlowStoreType> | null>(null);

export function useIsVersionCanvas() {
  return useContext(VersionCanvasContext) !== null;
}
