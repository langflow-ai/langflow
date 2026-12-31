import type { useQueryFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

export type VoiceStatus = {
  /** Null until the user turns a voice model on in Model Providers. */
  model: string | null;
};

export const useGetVoiceStatus: useQueryFunctionType<undefined, VoiceStatus> = (
  options,
) => {
  const { query } = UseRequestProcessor();

  const getVoiceStatusFn = async (): Promise<VoiceStatus> => {
    const { data } = await api.get<VoiceStatus>(
      `${getURL("VOICE_CONTROL")}/status`,
    );
    return data;
  };

  return query(["useGetVoiceStatus"], getVoiceStatusFn, options);
};
