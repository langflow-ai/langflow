import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import useFlowStore from "@/stores/flowStore";
import { parseActions } from "../helpers/parsing";
import {
  AGENT_TOOLS_FIELD,
  TOOLS_METADATA_FIELD,
} from "../tool-catalog.constants";
import type { ToolCopy } from "../tool-catalog.types";

/** Components wired into the Agent's Tools handle, as tool copies. */
export function useWiredTools(agentNodeId: string | undefined): ToolCopy[] {
  const sourceIds = useFlowStore(
    useShallow((state) =>
      state.edges
        .filter(
          (edge) =>
            edge.target === agentNodeId &&
            edge.data?.targetHandle?.fieldName === AGENT_TOOLS_FIELD,
        )
        .map((edge) => edge.source),
    ),
  );
  const sourceNodes = useFlowStore(
    useShallow((state) =>
      state.nodes.filter((node) => sourceIds.includes(node.id)),
    ),
  );

  return useMemo(
    () =>
      sourceNodes.flatMap((node) => {
        const component = node.data?.node;
        if (!component || typeof node.data.type !== "string") return [];
        return [
          {
            kind: "wired" as const,
            id: node.id,
            label: component.display_name || node.data.type,
            componentType: node.data.type,
            actions: parseActions(
              component.template?.[TOOLS_METADATA_FIELD]?.value,
            ),
          },
        ];
      }),
    [sourceNodes],
  );
}
