import { cloneDeep } from "lodash";
import { useCallback } from "react";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";

/** Rewrites one template field's value on another node, as an undoable user edit. */
export function useUpdateNodeField() {
  const setNode = useFlowStore((state) => state.setNode);
  const takeSnapshot = useFlowsManagerStore((state) => state.takeSnapshot);

  return useCallback(
    (
      nodeId: string,
      fieldName: string,
      update: (value: unknown) => unknown,
    ) => {
      takeSnapshot();
      setNode(
        nodeId,
        (old) => {
          const data = cloneDeep(old.data);
          const field = data.node?.template?.[fieldName];
          if (!field) return old;
          field.value = update(field.value);
          return { ...old, data };
        },
        true,
      );
    },
    [setNode, takeSnapshot],
  );
}
