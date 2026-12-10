import type { Connection } from "@xyflow/react";
import { create } from "zustand";

/**
 * Which field mapping the picker is open for.
 *
 * - `create`: a connection that can pass only one field of its output. No
 *   edge exists yet; canceling the picker adds nothing. When an edge's end was
 *   dragged here, `replaceEdgeId` names that edge. It stays as it was until
 *   the picker saves, which removes it and adds the mapped edge in one step.
 * - `edit`: an existing edge, mapped or able to be.
 * - `field`: a text, number, or true or false field that has no handle. The
 *   picker asks which output to read from too, then adds the mapped edge.
 */
export type FieldMappingRequest =
  | { mode: "create"; connection: Connection; replaceEdgeId?: string }
  | { mode: "edit"; edgeId: string }
  | { mode: "field"; nodeId: string; fieldName: string };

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
