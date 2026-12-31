import type { useQueryFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

export type VoiceModel = {
  provider: string;
  name: string;
  icon: string;
  /** The day the provider turns the model off, as YYYY-MM-DD, once it has set one. */
  shutdown_date: string | null;
};

export type VoiceModels = {
  voice: VoiceModel | null;
  action: VoiceModel | null;
  action_options: VoiceModel[];
};

/** Starts with the status key, so that whatever refreshes the status refreshes this too. */
export const VOICE_MODELS_KEY = ["useGetVoiceStatus", "models"];

export const useGetVoiceModels: useQueryFunctionType<undefined, VoiceModels> = (
  options,
) => {
  const { query } = UseRequestProcessor();

  const getVoiceModelsFn = async (): Promise<VoiceModels> => {
    const { data } = await api.get<VoiceModels>(
      `${getURL("VOICE_CONTROL")}/models`,
    );
    return data;
  };

  return query(VOICE_MODELS_KEY, getVoiceModelsFn, options);
};
