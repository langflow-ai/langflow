import type { ModelProviderWithStatus } from "@/controllers/API/queries/models/use-get-model-providers";
import type { ModelType } from "@/types/models";
import type { ModelOption } from "../types";
import { providerNamesMatch } from "./provider-identity";
import { recoverModelOption } from "./recover-model-option";

type CatalogModel = ModelProviderWithStatus["models"][number];

const isDeprecatedRow = (model: CatalogModel): boolean =>
  model.metadata?.deprecated === true;

/**
 * The catalog as GET /api/v1/models returns it without `include_deprecated`:
 * deprecated rows are removed, and so is a provider left with none of its
 * catalog rows. The picker fetches deprecated rows only to recognize a saved
 * deprecated model; everything else reads this view.
 */
export function withoutDeprecatedModels(
  providers: ModelProviderWithStatus[],
): ModelProviderWithStatus[] {
  if (!providers.some((provider) => provider.models?.some(isDeprecatedRow))) {
    return providers;
  }
  return providers.flatMap((provider) => {
    const models = provider.models ?? [];
    if (!models.some(isDeprecatedRow)) return [provider];
    const supported = models.filter((model) => !isDeprecatedRow(model));
    return supported.length > 0 ? [{ ...provider, models: supported }] : [];
  });
}

export interface SavedModelDeprecatedParams {
  savedValue: ModelOption | undefined;
  /** The catalog fetched with deprecated rows included. */
  providers: ModelProviderWithStatus[] | undefined;
  modelType: ModelType;
}

/**
 * Whether the catalog flags the saved model deprecated. A deprecated model is
 * left out of the picker's choices and can never be turned on, but a flow that
 * already uses it keeps it until the user picks a replacement.
 */
export function isSavedModelDeprecated({
  savedValue,
  providers,
  modelType,
}: SavedModelDeprecatedParams): boolean {
  const saved = recoverModelOption(savedValue);
  if (!saved?.name || !saved.provider || !providers) return false;
  const isDecision = modelType === "decision";
  return providers.some(
    (provider) =>
      providerNamesMatch(provider.provider, saved.provider) &&
      (provider.models ?? []).some(
        // A decision row never stands in for a language model, nor the reverse.
        (model) =>
          model.model_name === saved.name &&
          (model.metadata?.model_type === "decision") === isDecision &&
          isDeprecatedRow(model),
      ),
  );
}
