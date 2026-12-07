import { useCallback, useEffect, useRef, useState } from "react";
import { queryClient } from "@/contexts";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";

export type LiveVoiceState =
  | "idle"
  | "connecting"
  | "listening"
  | "thinking"
  | "speaking";

interface UseLiveVoiceProps {
  flowId: string | null | undefined;
  /** Playground session the flow runs in, so voice turns show up in this chat. */
  sessionId: string | null | undefined;
  onError: (message: string) => void;
}

interface LiveEvent {
  type: string;
  delta?: string;
  delegation?: { id: string };
}

// GPT-Live sends no "done speaking" event we rely on; the orb drops back to
// listening once the model's transcript has been quiet this long.
const SPEAKING_IDLE_MS = 1200;
const ICE_GATHER_TIMEOUT_MS = 10_000;
// Lets session.close reach GPT-Live before the connection drops; closing the
// peer connection ends the session (and billing) either way.
const CLOSE_GRACE_MS = 2000;
const METER_SAMPLES = 512;

export const errorMessage = (error: unknown): string => {
  const detail = (error as { response?: { data?: { detail?: unknown } } })
    ?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && "message" in detail) {
    return String((detail as { message: unknown }).message);
  }
  return error instanceof Error ? error.message : String(error);
};

export const waitForIce = (pc: RTCPeerConnection) =>
  new Promise<void>((resolve) => {
    if (pc.iceGatheringState === "complete") return resolve();
    const timer = setTimeout(resolve, ICE_GATHER_TIMEOUT_MS);
    pc.onicegatheringstatechange = () => {
      if (pc.iceGatheringState === "complete") {
        clearTimeout(timer);
        resolve();
      }
    };
  });

/**
 * A full-duplex voice call with the flow: the browser streams audio straight to
 * the voice provider over WebRTC. Langflow attaches to the same call on the server,
 * runs the flow whenever a question is handed off and saves the turns (see backend
 * api/v1/voice_live.py). Against a backend without server control the browser does
 * those two jobs itself.
 */
export function useLiveVoice({
  flowId,
  sessionId,
  onError,
}: UseLiveVoiceProps) {
  const [state, setState] = useState<LiveVoiceState>("idle");
  const [caption, setCaption] = useState("");
  // Who the caption is quoting, so the caller's words and the agent's read differently.
  const [captionSpeaker, setCaptionSpeaker] = useState<"caller" | "agent">(
    "caller",
  );
  const [muted, setMuted] = useState(false);
  const pcRef = useRef<RTCPeerConnection | null>(null);
  const eventsRef = useRef<RTCDataChannel | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const saveTurnRef = useRef<(() => void) | null>(null);
  const speakingTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  // Loudness of the caller's mic and the agent's voice, for the call bar's glow.
  const meterRef = useRef<{
    ctx: AudioContext;
    analysers: AnalyserNode[];
  } | null>(null);
  const meter = useCallback((stream: MediaStream) => {
    if (typeof AudioContext === "undefined") return;
    meterRef.current ??= { ctx: new AudioContext(), analysers: [] };
    const { ctx, analysers } = meterRef.current;
    // Created after the microphone prompt, outside the click, so the browser may
    // start it paused; a paused meter reads silence.
    if (ctx.state === "suspended") void ctx.resume();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = METER_SAMPLES;
    // Measured only, never played: the agent's voice already plays through <audio>.
    ctx.createMediaStreamSource(stream).connect(analyser);
    analysers.push(analyser);
  }, []);

  const stop = useCallback(() => {
    const pc = pcRef.current;
    pcRef.current = null;
    saveTurnRef.current?.();
    saveTurnRef.current = null;
    clearTimeout(speakingTimer.current);
    if (audioRef.current) audioRef.current.srcObject = null;
    setState("idle");
    setCaption("");
    setMuted(false);
    void meterRef.current?.ctx.close();
    meterRef.current = null;
    if (!pc) return;
    pc.getSenders().forEach((sender) => sender.track?.stop());
    if (eventsRef.current?.readyState === "open") {
      eventsRef.current.send(JSON.stringify({ type: "session.close" }));
    }
    setTimeout(() => {
      pc.close();
      // The server saves the call's last turn once the call ends.
      void queryClient.invalidateQueries({ queryKey: ["useGetMessagesQuery"] });
    }, CLOSE_GRACE_MS);
  }, []);

  // Leaving the Playground ends the call.
  useEffect(() => stop, [stop]);

  const start = useCallback(async () => {
    if (!flowId || pcRef.current) return;
    setState("connecting");
    const pc = new RTCPeerConnection();
    pcRef.current = pc;
    try {
      const audio = audioRef.current ?? new Audio();
      audio.autoplay = true;
      audioRef.current = audio;
      pc.ontrack = (event) => {
        audio.srcObject = event.streams[0];
        meter(event.streams[0]);
      };

      const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (pcRef.current !== pc) {
        // Ended while the browser was asking for the microphone.
        mic.getTracks().forEach((track) => track.stop());
        return;
      }
      // The mic stays open while the model talks: that is what makes it full duplex.
      mic.getTracks().forEach((track) => pc.addTrack(track, mic));
      meter(mic);

      // Must exist before the offer so it is part of the negotiated session.
      const events = pc.createDataChannel("oai-events");
      eventsRef.current = events;
      const turn = { user: "", agent: "", agentSpoke: false, delegated: false };
      // With server control Langflow answers handoffs and saves turns over its own
      // link to the call; the browser only plays audio and shows progress.
      const call = { serverControl: false };
      const refreshChat = () =>
        queryClient.invalidateQueries({ queryKey: ["useGetMessagesQuery"] });
      const send = (payload: object) => {
        if (events.readyState === "open") events.send(JSON.stringify(payload));
      };

      // A turn the flow answered is already saved by the flow run; save the rest
      // (greetings, small talk) so the whole call shows in the Playground chat.
      const saveTurn = () => {
        const userText = turn.user.trim();
        const agentText = turn.agent.trim();
        const skip = turn.delegated || (!userText && !agentText);
        Object.assign(turn, {
          user: "",
          agent: "",
          agentSpoke: false,
          delegated: false,
        });
        if (call.serverControl) {
          void refreshChat();
          return;
        }
        if (skip) return;
        api
          .post(`${getURL("VOICE")}/live/${flowId}/transcript`, {
            session_id: sessionIdRef.current || flowId,
            user_text: userText,
            agent_text: agentText,
          })
          .then(refreshChat)
          .catch((error) => onErrorRef.current(errorMessage(error)));
      };
      saveTurnRef.current = saveTurn;

      const delegate = async (delegationId: string) => {
        const ask = turn.user.trim();
        turn.user = "";
        setState("thinking");
        let answer = "Sorry, I didn't catch that. Could you say it again?";
        if (ask) {
          try {
            const { data } = await api.post(
              `${getURL("VOICE")}/live/${flowId}/delegate`,
              { text: ask, session_id: sessionIdRef.current || flowId },
            );
            answer = data.text || "The flow returned no answer.";
            queryClient.invalidateQueries({
              queryKey: ["useGetMessagesQuery"],
            });
          } catch (error) {
            answer = "The flow failed to answer.";
            onErrorRef.current(errorMessage(error));
          }
        }
        // commentary is what GPT-Live says aloud for this delegation.
        send({
          type: "session.commentary.append",
          event_id: crypto.randomUUID(),
          delegation_id: delegationId,
          content: answer,
        });
      };

      events.onmessage = (message) => {
        const event = JSON.parse(message.data) as LiveEvent;
        switch (event.type) {
          case "session.input_transcript.delta":
            // A new user turn starts once the model has spoken, so the flow
            // gets only this turn, not the whole call.
            if (turn.agentSpoke) saveTurn();
            turn.user += event.delta ?? "";
            setCaption(turn.user);
            setCaptionSpeaker("caller");
            break;
          case "session.output_transcript.delta":
            turn.agentSpoke = true;
            turn.agent += event.delta ?? "";
            setCaption(turn.agent);
            setCaptionSpeaker("agent");
            setState("speaking");
            clearTimeout(speakingTimer.current);
            speakingTimer.current = setTimeout(
              () => setState((s) => (s === "speaking" ? "listening" : s)),
              SPEAKING_IDLE_MS,
            );
            break;
          case "session.delegation.created":
            turn.delegated = true;
            if (call.serverControl) setState("thinking");
            else if (event.delegation) void delegate(event.delegation.id);
            break;
          case "session.closed":
            if (pcRef.current === pc) stop();
            break;
        }
      };

      await pc.setLocalDescription(await pc.createOffer());
      await waitForIce(pc);
      const { data } = await api.post(
        `${getURL("VOICE")}/live/${flowId}/session`,
        {
          sdp: pc.localDescription?.sdp,
          session_id: sessionIdRef.current || flowId,
          server_control: true,
        },
      );
      if (pcRef.current !== pc) return;
      call.serverControl = data.server_control === true;
      await pc.setRemoteDescription({
        type: "answer",
        sdp: data.transport.sdp,
      });
      setState("listening");
    } catch (error) {
      if (pcRef.current !== pc) return;
      stop();
      onErrorRef.current(errorMessage(error));
    }
  }, [flowId, stop, meter]);

  // Muting stops sending the caller's audio; the call and the agent's voice stay up.
  const toggleMute = useCallback(() => {
    const senders = pcRef.current?.getSenders() ?? [];
    setMuted((wasMuted) => {
      senders.forEach((sender) => {
        if (sender.track) sender.track.enabled = wasMuted;
      });
      return !wasMuted;
    });
  }, []);

  /** How loud the call is right now, 0 to 1: whichever of caller or agent is louder. */
  const getLevel = useCallback(() => {
    const analysers = meterRef.current?.analysers ?? [];
    const samples = new Uint8Array(METER_SAMPLES);
    let level = 0;
    for (const analyser of analysers) {
      analyser.getByteTimeDomainData(samples);
      let sum = 0;
      for (const sample of samples) sum += ((sample - 128) / 128) ** 2;
      level = Math.max(level, Math.sqrt(sum / samples.length));
    }
    // Speech rarely passes 0.25 RMS; stretch it to fill the range.
    return Math.min(1, level * 4);
  }, []);

  return {
    state,
    caption,
    captionSpeaker,
    muted,
    start,
    stop,
    toggleMute,
    getLevel,
  };
}
