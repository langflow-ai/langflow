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

export type ActionModelChoice = { provider: string; name: string };

export type VoiceAnswer = {
  sdp: string;
  /** Set when the voice provider does not run it, so this tab asks for each step. */
  action_model: ActionModelChoice | null;
};

export type ActionItem =
  | { role: "user"; text: string }
  | { role: "assistant"; message: Record<string, unknown> }
  | { role: "tool"; call_id: string; name: string; output: string };

export type ActionStep = {
  text: string;
  calls: { call_id: string; name: string; arguments: string }[];
  message: Record<string, unknown>;
};

/** Trades the browser's WebRTC offer for the provider's answer. The API key stays on the server. */
export async function createVoiceSession(
  sdp: string,
  context: VoiceSessionContext,
  history: VoiceTurn[],
  signal: AbortSignal,
): Promise<VoiceAnswer> {
  const { data } = await api.post<VoiceAnswer>(
    `${getURL("VOICE_CONTROL")}/sessions`,
    { sdp, context, history },
    { signal },
  );
  return data;
}

export async function decideVoiceAction(
  model: ActionModelChoice,
  items: ActionItem[],
  context: VoiceSessionContext,
  signal: AbortSignal,
): Promise<ActionStep> {
  const { data } = await api.post<ActionStep>(
    `${getURL("VOICE_CONTROL")}/actions`,
    { model, items, context },
    { signal },
  );
  return data;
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
