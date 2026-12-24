import { useUpdateNodeInternals } from "@xyflow/react";
import { cloneDeep, debounce } from "lodash";
import { useCallback, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import { DEBOUNCE_FIELD_LIST } from "@/constants/constants";
import { usePostTemplateValue } from "@/controllers/API/queries/nodes/use-post-template-value";
import { track } from "@/customization/utils/analytics";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { APIClassType, InputFieldType } from "@/types/api";
import type { AllNodeType } from "@/types/flow";
import { mutateTemplate } from "../helpers/mutate-template";

const DEBOUNCE_TIME_1_SECOND = 1000;

// Must match ALL_OPERATION_FIELDS in data_operations.py
const DATA_OPERATIONS_OPERATION_FIELDS = [
  "select_keys_input",
  "filter_key",
  "operator",
  "filter_values",
  "append_update_data",
  "remove_keys_input",
  "rename_keys_input",
  "mapped_json_display",
  "selected_key",
  "query",
];

export type handleOnNewValueType = (
  changes: Partial<InputFieldType>,
  options?: {
    skipSnapshot?: boolean;
    setNodeClass?: (node: APIClassType) => void;
  },
) => void;

// The request goes out after the store already holds the new server, so the
// backend cannot read the node's previous server anywhere else. Request-only:
// the stored node never carries this field.
const withPreviousMcpServer = (
  requestNode: APIClassType,
  previousNode: APIClassType,
  name: string,
): APIClassType => {
  if (name !== "mcp_server") return requestNode;
  const previous = previousNode.template?.mcp_server?.value;
  return {
    ...requestNode,
    template: {
      ...requestNode.template,
      _frontend_node_previous_mcp_server: {
        value:
          typeof previous === "string" ? previous : (previous?.name ?? null),
      },
    },
  } as APIClassType;
};

// Same reason as the MCP server: the backend clears the credential of the
// provider the user switched away from (LE-3740). Request-only.
const withPreviousModel = (
  requestNode: APIClassType,
  previousModel: { value: unknown } | null,
): APIClassType => {
  if (!previousModel) return requestNode;
  return {
    ...requestNode,
    template: {
      ...requestNode.template,
      _frontend_node_previous_model: previousModel,
    },
  } as unknown as APIClassType;
};

// Credential edits per node. A key the user enters belongs to the model the node
// shows, so it ends the model edits that still named the previous key's owner.
const credentialEdits = new Map<string, number>();

const useHandleOnNewValue = ({
  node,
  nodeId,
  name,
  setNode: setNodeExternal,
}: {
  node: APIClassType;
  nodeId: string;
  name: string;
  setNode?: (
    id: string,
    update: AllNodeType | ((oldState: AllNodeType) => AllNodeType),
  ) => void;
}) => {
  const { t } = useTranslation();
  const takeSnapshot = useFlowsManagerStore((state) => state.takeSnapshot);
  const setNode = setNodeExternal ?? useFlowStore((state) => state.setNode);
  const updateNodeInternals = useUpdateNodeInternals();
  const setErrorData = useAlertStore((state) => state.setErrorData);

  // Memoize the postTemplateValue hook to prevent unnecessary re-renders
  const postTemplateValue = usePostTemplateValue(
    useMemo(
      () => ({
        parameterId: name,
        nodeId,
        node,
        tool_mode: node.tool_mode ?? false,
      }),
      [name, nodeId, node, node.tool_mode],
    ),
  );

  // Memoize the node update function
  const updateNodeState = useCallback(
    (newNode: APIClassType) => {
      setNode(
        nodeId,
        (oldNode) => {
          const newData = cloneDeep(oldNode.data);
          newData.node = newNode;
          return {
            ...oldNode,
            data: newData,
          };
        },
        true,
        () => {
          updateNodeInternals(nodeId);
        },
      );
    },
    [nodeId, setNode, updateNodeInternals],
  );

  // biome-ignore lint/suspicious/noExplicitAny: legacy
  const debouncedMutateRef = useRef<any>(null);
  // The model whose credentials the node still holds: edits the backend has not
  // answered yet did not clear them, so the first of those edits names it.
  const credentialModelRef = useRef<{
    value: unknown;
    credentialEdits: number;
  } | null>(null);

  const handleOnNewValue: handleOnNewValueType = useCallback(
    async (changes, options?) => {
      const newNode = cloneDeep(node);
      const template = newNode.template;

      // Debounced tracking
      track("Component Edited", { nodeId });

      if (nodeId.toLowerCase().includes("astra") && name === "database_name") {
        track("Database Selected", { nodeId, databaseName: changes.value });
      }

      if (!template) {
        setErrorData({ title: t("errors.templateNotFound") });
        return;
      }

      const parameter = template[name];

      if (!parameter) {
        setErrorData({ title: t("errors.parameterNotFound") });
        return;
      }

      const shouldDebounce = DEBOUNCE_FIELD_LIST.includes(
        parameter?._input_type,
      );

      if (!options?.skipSnapshot) takeSnapshot();

      if (parameter._input_type === "SecretStrInput" || parameter.password) {
        credentialEdits.set(nodeId, (credentialEdits.get(nodeId) ?? 0) + 1);
      }

      Object.entries(changes).forEach(([key, value]) => {
        if (value !== undefined) parameter[key] = value;
      });

      // When Data Operations "operations" list is cleared, optimistically hide operation-specific fields
      // so the UI updates immediately without waiting for the debounced API response
      if (
        name === "operations" &&
        Array.isArray(changes.value) &&
        changes.value.length === 0 &&
        node.display_name === "Data Operations"
      ) {
        for (const field of DATA_OPERATIONS_OPERATION_FIELDS) {
          if (
            template[field] &&
            typeof template[field] === "object" &&
            "show" in template[field]
          ) {
            template[field].show = false;
          }
        }
      }

      const shouldUpdate = parameter.real_time_refresh;

      const setNodeClass = (newNodeClass: APIClassType) => {
        credentialModelRef.current = null;
        options?.setNodeClass?.(newNodeClass);
        updateNodeState(newNodeClass);
      };

      if (shouldUpdate && changes.value !== undefined) {
        if (parameter.type === "model") {
          const edits = credentialEdits.get(nodeId) ?? 0;
          if (credentialModelRef.current?.credentialEdits !== edits) {
            credentialModelRef.current = {
              value: node.template?.[name]?.value ?? null,
              credentialEdits: edits,
            };
          }
        }
        if (!debouncedMutateRef.current) {
          debouncedMutateRef.current = debounce(
            async (
              value,
              node,
              setNodeClassFn,
              postTemplateFn,
              setErrorDataFn,
            ) => {
              await mutateTemplate(
                value,
                nodeId,
                node,
                setNodeClassFn,
                postTemplateFn,
                setErrorDataFn,
              );
            },
            shouldDebounce ? DEBOUNCE_TIME_1_SECOND : 0,
          );
        }
        debouncedMutateRef.current(
          changes.value,
          withPreviousModel(
            withPreviousMcpServer(newNode, node, name),
            parameter.type === "model" && credentialModelRef.current
              ? { value: credentialModelRef.current.value }
              : null,
          ),
          setNodeClass,
          postTemplateValue,
          setErrorData,
        );
      }

      updateNodeState(newNode);
    },
    [
      node,
      nodeId,
      name,
      takeSnapshot,
      postTemplateValue,
      setErrorData,
      updateNodeState,
    ],
  );

  return { handleOnNewValue };
};

export default useHandleOnNewValue;
