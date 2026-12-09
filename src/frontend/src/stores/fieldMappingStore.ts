import type { Connection } from "@xyflow/react";
import { create } from "zustand";

/**
 * Which field mapping the picker is open for.
 *
 * - `create`: a connection that can pass only one field of its output. No
 *   edge exists yet; canceling the picker adds nothing.
 * - `edit`: an existing edge, mapped or able to be.
 */
export type FieldMappingRequest =
  | { mode: "create"; connection: Connection }
  | { mode: "edit"; edgeId: string };

type FieldMappingStoreType = {
  request: FieldMappingRequest | null;
  openFieldMapping: (request: FieldMappingRequest) => void;
  closeFieldMapping: () => void;
};

export const useFieldMappingStore = create<FieldMappingStoreType>((set) => ({
  request: null,
  openFieldMapping: (request) => set({ request }),
  closeFieldMapping: () => set({ request: null }),
}));
