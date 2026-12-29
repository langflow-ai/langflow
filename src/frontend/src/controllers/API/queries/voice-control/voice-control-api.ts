import { api } from "../../api";
import { getURL } from "../../helpers/constants";

export type VoiceSessionContext = {
  path: string;
  flow_id?: string;
  flow_name?: string;
};

export type VoiceTurn = { role: "user" | "assistant"; text: string };

export type VoiceToolResult = {
  result: string;
  is_error: boolean;
  /** Whether the call may have changed the flow in `flow_id`. */
  changed: boolean;
  flow_id: string | null;
};

/** Trades the browser's WebRTC offer for the provider's answer. The API key stays on the server. */
export async function createVoiceSession(
  sdp: string,
  context: VoiceSessionContext,
  history: VoiceTurn[],
  signal: AbortSignal,
): Promise<string> {
  const { data } = await api.post<{ sdp: string }>(
    `${getURL("VOICE_CONTROL")}/sessions`,
    { sdp, context, history },
    { signal },
  );
  return data.sdp;
}

export async function runVoiceTool(
  name: string,
  body: {
    arguments: Record<string, unknown>;
    open_flow_id?: string;
    /** Whether that flow is on the canvas, where the person can undo. */
    on_canvas?: boolean;
    approved?: boolean;
  },
  signal: AbortSignal,
): Promise<VoiceToolResult> {
  const { data } = await api.post<VoiceToolResult>(
    `${getURL("VOICE_CONTROL")}/tools/${encodeURIComponent(name)}`,
    body,
    { signal },
  );
  return data;
}

export async function getFlowName(flowId: string): Promise<string> {
  const { data } = await api.get<{ name: string }>(
    `${getURL("FLOWS")}/${encodeURIComponent(flowId)}`,
  );
  return data.name;
}
