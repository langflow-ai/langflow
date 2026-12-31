import type { UseMutationResult } from "@tanstack/react-query";
import type { useMutationFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import { VOICE_MODELS_KEY, type VoiceModels } from "./use-get-voice-models";
import type { ActionModelChoice } from "./voice-control-api";

export const useSetActionModel: useMutationFunctionType<
  undefined,
  ActionModelChoice,
  VoiceModels,
  Error
> = (options?) => {
  const { mutate, queryClient } = UseRequestProcessor();

  const setActionModelFn = async (
    model: ActionModelChoice,
  ): Promise<VoiceModels> => {
    const { data } = await api.put<VoiceModels>(
      `${getURL("VOICE_CONTROL")}/action-model`,
      model,
    );
    queryClient.setQueryData(VOICE_MODELS_KEY, data);
    return data;
  };

  const mutation: UseMutationResult<VoiceModels, Error, ActionModelChoice> =
    mutate(["useSetActionModel"], setActionModelFn, options);

  return mutation;
};
