import { useCallback, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { v4 as uuidv4 } from "uuid";
import { getAxiosErrorDetail } from "@/controllers/API/helpers/get-axios-error-message";
import { usePostTemplateValue } from "@/controllers/API/queries/nodes/use-post-template-value";
import { withTransientErrorRetry } from "@/controllers/API/services/request-processor";
import type { APIClassType } from "@/types/api";
import { parseActions } from "../helpers/parsing";
import {
  ATTACH_MAX_RETRIES,
  ATTACH_NODE_ID_SUFFIX,
  TOOLS_METADATA_FIELD,
} from "../tool-catalog.constants";
import type { CatalogOption, CatalogRow } from "../tool-catalog.types";

/**
 * Loads a picked component's actions through the Tool Mode update call and
 * hands back a new catalog row. A failure sets `error`, adds nothing and
 * resolves false.
 */
export function useAttachTool({
  agentNodeId,
  agentNode,
  onAttached,
}: {
  agentNodeId: string;
  agentNode: APIClassType;
  onAttached: (row: CatalogRow) => void;
}) {
  const { t } = useTranslation();
  const postTemplateValue = usePostTemplateValue({
    node: agentNode,
    nodeId: `${agentNodeId}${ATTACH_NODE_ID_SUFFIX}`,
    parameterId: "tool_mode",
  });
  const [pendingType, setPendingType] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const isPending = useRef(false);

  const attach = useCallback(
    async (option: CatalogOption): Promise<boolean> => {
      if (isPending.current) return false;
      isPending.current = true;
      setPendingType(option.componentType);
      setError(null);
      const name = option.component.display_name || option.componentType;
      try {
        // usePostTemplateValue never retries; here a 5xx or dropped request
        // gets a couple more tries and a 4xx none.
        const post = withTransientErrorRetry(
          postTemplateValue.mutateAsync,
          ATTACH_MAX_RETRIES,
        );
        const response = await post({
          value: true,
          template: option.component.template,
          tool_mode: true,
        });
        const actions = parseActions(
          response?.template?.[TOOLS_METADATA_FIELD]?.value,
        );
        if (actions.length === 0) {
          setError(
            t("toolCatalog.attachFailed", {
              name,
              detail: t("toolCatalog.noActionsReturned"),
            }),
          );
          return false;
        }
        onAttached({
          id: uuidv4(),
          component_type: option.componentType,
          display_name: name,
          label: name,
          icon: option.component.icon ?? "",
          category: option.category,
          status: true,
          settings: {},
          settings_load_from_db: [],
          actions,
          searchable: true,
        });
        return true;
      } catch (caught) {
        const detail = getAxiosErrorDetail(
          caught,
          t("toolCatalog.requestFailed"),
        );
        setError(t("toolCatalog.attachFailed", { name, detail }));
        return false;
      } finally {
        isPending.current = false;
        setPendingType(null);
      }
    },
    [postTemplateValue.mutateAsync, onAttached, t],
  );

  const clearError = useCallback(() => setError(null), []);

  return { attach, pendingType, error, clearError };
}
