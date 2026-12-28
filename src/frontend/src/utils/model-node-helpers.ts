import {
  findSameProviderOption,
  matchesModelIdentity,
} from "@/components/core/parameterRenderComponent/components/modelInputComponent/helpers/model-option-identity";
import { providerNamesMatch } from "@/components/core/parameterRenderComponent/components/modelInputComponent/helpers/provider-identity";
import type {
  APIClassType,
  APITemplateType,
  ModelOptionType,
} from "@/types/api";
import type { AllNodeType } from "@/types/flow";
import { isUserOwnedModelKind, modelKindOfField } from "./model-kind";

/** Checks if a node has a model-type input field */
export function isModelNode(node: AllNodeType): boolean {
  if (node.type !== "genericNode") return false;
  const template = node.data?.node?.template;
  if (!template) return false;

  // biome-ignore lint/suspicious/noExplicitAny: legacy
  return Object.values(template).some((field: any) => field?.type === "model");
}

/**
 * The model fields a refresh must cover: every shown one. Smart Router has a
 * language and a decision model field and shows one per mode. A node whose
 * model fields are all hidden falls back to its first, as before.
 */
export function findModelFieldKeys(template: APITemplateType): string[] {
  const keys = Object.keys(template).filter(
    (key) => template[key]?.type === "model",
  );
  const shown = keys.filter((key) => template[key]?.show !== false);
  return shown.length > 0 ? shown : keys.slice(0, 1);
}

/** Builds the refresh API payload with flow context */
export function buildRefreshPayload(
  template: APITemplateType,
  flowId: string | undefined,
  folderId: string | undefined,
  // biome-ignore lint/suspicious/noExplicitAny: legacy
): Record<string, any> {
  return {
    ...template,
    ...(flowId && { _frontend_node_flow_id: { value: flowId } }),
    ...(folderId && { _frontend_node_folder_id: { value: folderId } }),
    is_refresh: true,
  };
}

/** Creates an updated node with new template data */
export function createUpdatedNode(
  currentNode: AllNodeType,
  updatedTemplate: APITemplateType,
  updatedOutputs?: APIClassType["outputs"],
): AllNodeType {
  return {
    ...currentNode,
    data: {
      ...currentNode.data,
      node: {
        ...currentNode.data.node,
        template: updatedTemplate,
        outputs: updatedOutputs ?? currentNode.data.node.outputs,
      },
    },
  };
}

/** The model field with `option` as its selection. */
function withSelectedModel(
  template: APITemplateType,
  modelFieldKey: string,
  option: ModelOptionType,
): APITemplateType {
  return {
    ...template,
    [modelFieldKey]: {
      ...template[modelFieldKey],
      value: [
        {
          ...(option.id && { id: option.id }),
          name: option.name,
          icon: option.icon || "Bot",
          provider: option.provider || "Unknown",
          metadata: option.metadata ?? {},
        },
      ],
    },
  };
}

/**
 * Corrects a language or embedding model that the refreshed options no longer
 * list. A saved model is only ever replaced by one of the same provider, and
 * stays as saved without one or while its provider is disconnected: this runs
 * on every flow open, and another provider would receive the flow's messages
 * without the user having picked it (LE-3716).
 */
export function validateModelValue(
  template: APITemplateType,
  modelFieldKey: string,
  providerConfiguration?: ReadonlyMap<string, boolean>,
): APITemplateType {
  const modelField = template[modelFieldKey];
  if (!modelField) return template;
  // Only language and embedding fields are corrected on load. A missing or
  // unavailable decision model stays as saved and fails clearly when the flow
  // runs, and a field of unknown kind is left for the picker to refuse.
  const kind = modelKindOfField(modelField);
  if (kind === null || isUserOwnedModelKind(kind)) return template;

  // Filter out disabled provider placeholders to get actual available models
  const availableOptions: ModelOptionType[] = (modelField.options || []).filter(
    (opt: ModelOptionType) => !opt?.metadata?.is_disabled_provider,
  );
  const currentModel = Array.isArray(modelField.value)
    ? modelField.value[0]
    : modelField.value;

  if (
    currentModel?.name &&
    availableOptions.some((opt) => matchesModelIdentity(opt, currentModel))
  ) {
    return template;
  }

  if (currentModel?.name && currentModel.provider) {
    const replacement =
      providerConfiguration?.get(currentModel.provider) === false
        ? undefined
        : findSameProviderOption(availableOptions, currentModel);
    return replacement
      ? withSelectedModel(template, modelFieldKey, replacement)
      : template;
  }

  // Nothing names a provider yet: take the first available model.
  if (availableOptions.length > 0) {
    return withSelectedModel(template, modelFieldKey, availableOptions[0]);
  }

  // No available options - clear the value
  return {
    ...template,
    [modelFieldKey]: {
      ...modelField,
      value: [],
    },
  };
}

/** The field every provider's API key maps to (`mapping_field` in the backend). */
const PROVIDER_KEY_FIELD = "api_key";

/**
 * Empties the API key when a model field moves to another provider: a key
 * belongs to the provider it was entered for (LE-3716). Mutates `template`;
 * call it in the same update as the model so the two are never stored apart. A
 * key entered before the first model, or after the switch, is the user's
 * choice and stays.
 */
export function dropPreviousProviderKey(
  template: APITemplateType,
  fieldName: string,
  previousValue: unknown,
): void {
  const keyField = template[PROVIDER_KEY_FIELD];
  const modelField = template[fieldName];
  if (!keyField || modelField?.type !== "model") return;
  // The key belongs to the language or embedding model, never a decision one.
  if (isUserOwnedModelKind(modelKindOfField(modelField))) return;

  const previous = selectedModelOf(previousValue);
  if (!previous) return;
  const next = selectedModelOf(modelField.value);
  if (
    previous.provider &&
    next?.provider &&
    providerNamesMatch(previous.provider, next.provider)
  ) {
    return;
  }
  keyField.value = "";
  keyField.load_from_db = false;
}

/** The selection a model field value holds, whatever shape it was saved in. */
function selectedModelOf(value: unknown): { provider?: string } | null {
  const selected = Array.isArray(value) ? value[0] : value;
  if (!selected) return null;
  // A bare model name says nothing about the provider.
  return typeof selected === "object" ? selected : {};
}
