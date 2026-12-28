import { useEffect } from "react";
import type { handleOnNewValueType } from "@/CustomNodes/hooks/use-handle-new-value";
import type { ModelProviderWithStatus } from "@/controllers/API/queries/models/use-get-model-providers";
import type { ModelType } from "@/types/models";
import { isUserOwnedModelKind } from "@/utils/model-kind";
import {
  findSameProviderOption,
  matchesModelIdentity,
} from "../helpers/model-option-identity";
import { providerNamesMatch } from "../helpers/provider-identity";
import { recoverModelOption } from "../helpers/recover-model-option";
import {
  isSavedDecisionModelNeverSwitchedOn,
  isSavedModelUnavailable,
} from "../helpers/saved-model-availability";
import type { ModelOption } from "../types";

export interface UseAutoSelectModelParams {
  flatOptions: ModelOption[];
  value: ModelOption[] | undefined;
  handleOnNewValue: handleOnNewValueType;
  isConnectionMode: boolean;
  providers: ModelProviderWithStatus[] | undefined;
  /**
   * Whether both the provider list and the enabled-models map reflect settled
   * server state. While it is false nothing is auto-selected — a mid-flight
   * fetch must not be read as "the saved model is gone".
   */
  modelStatusIsReliable: boolean;
  /** The user's enabled-models map; a model absent from it (and from the catalog) is restricted, not stale. */
  enabledModels?: Record<string, Record<string, boolean>>;
  /** The models of this kind the user switched off in Model Providers, by provider. */
  switchedOffModels?: Record<string, Record<string, boolean>>;
  /** The field's kind; a decision field is never replaced, only cleared (see isUserOwnedModelKind). */
  modelType: ModelType;
}

/**
 * Replaces a saved value that went stale — its provider is known but no longer
 * offers the model — with another model of the same provider. Without one, for
 * example because the provider was disconnected, the saved model stays: moving
 * to another provider would send it the flow's messages, and save that choice
 * (LE-3716). An empty value is left empty (LE-2168). A model that is no longer
 * offered at all — restricted by an administrator or removed from the catalog —
 * is left in place too, so the restriction stays visible instead of being
 * papered over by a silent swap (LE-1960). A decision field is never given another
 * model, not even another provider's decision model (LE-3129). One the user
 * switched off in Model Providers is kept: the run refuses it, and clearing it
 * would be saved, so switching it back on would not bring it back (LE-3438).
 * One never switched on would still run, so it is cleared and the user picks
 * again (LE-3117 F4). Extracted from ModelInputComponent (LE-1736 W24).
 */
export function useAutoSelectModel({
  flatOptions,
  value,
  handleOnNewValue,
  isConnectionMode,
  providers,
  modelStatusIsReliable,
  enabledModels,
  switchedOffModels,
  modelType,
}: UseAutoSelectModelParams): void {
  useEffect(() => {
    if (isUserOwnedModelKind(modelType)) {
      if (
        !isConnectionMode &&
        isSavedDecisionModelNeverSwitchedOn({
          savedValue: value?.[0],
          flatOptions,
          providers,
          switchedOffModels,
          modelStatusIsReliable,
        })
      ) {
        handleOnNewValue({ value: [] });
      }
      return;
    }
    if (
      !modelStatusIsReliable ||
      flatOptions.length === 0 ||
      isConnectionMode
    ) {
      return;
    }

    const isEmpty = !value || value.length === 0;

    let replacement: ModelOption | undefined;
    if (!isEmpty) {
      // The options and the trigger read the recovered identity, so this must too.
      const saved = recoverModelOption(value[0]) ?? value[0];
      const inOptions = flatOptions.some((option) =>
        matchesModelIdentity(option, saved),
      );
      // A known provider that no longer offers the model is stale; an unknown
      // one we cannot judge.
      if (
        !inOptions &&
        providers?.some((p) =>
          providerNamesMatch(p.provider, saved.provider),
        ) &&
        !isSavedModelUnavailable({
          savedValue: saved,
          providers,
          enabledModels,
          modelStatusIsReliable,
        })
      ) {
        replacement = findSameProviderOption(flatOptions, saved);
      }
    }

    // Only a stale selection is replaced: an unvalidated env-harvested credential
    // already marks a provider enabled, so filling an empty field pre-selected one (LE-2168).
    if (!replacement) return;

    const newValue = [
      {
        ...(replacement.id && { id: replacement.id }),
        name: replacement.name,
        icon: replacement.icon || "Bot",
        provider: replacement.provider || "Unknown",
        metadata: replacement.metadata ?? {},
      },
    ];
    handleOnNewValue({ value: newValue });
  }, [
    flatOptions,
    value,
    handleOnNewValue,
    isConnectionMode,
    providers,
    modelStatusIsReliable,
    enabledModels,
    switchedOffModels,
    modelType,
  ]);
}
