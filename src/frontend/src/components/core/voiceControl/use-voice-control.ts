import axios from "axios";
import { useCallback, useEffect, useRef } from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { useSendMessage } from "@/components/core/playgroundComponent/chat-view/hooks/use-send-message";
import { createVoiceSession } from "@/controllers/API/queries/voice-control/voice-control-api";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import useSaveFlow from "@/hooks/flows/use-save-flow";
import { useRefreshModelInputs } from "@/hooks/use-refresh-model-inputs";
import useFlowStore from "@/stores/flowStore";
import { useSessionManagerStore } from "@/stores/sessionManagerStore";
import {
  useVoiceControlStore,
  type VoiceErrorCode,
} from "@/stores/voiceControlStore";
import { useVoiceStore } from "@/stores/voiceStore";
import { openFlowId } from "./flow-canvas";
import { WIDGET_ATTRIBUTE } from "./screen-map";
import { takeSession } from "./session-lock";
import { type RunnerDeps, ToolRunner } from "./tool-runner";
import { useScreenNotes } from "./use-screen-notes";
import { useWakeWord } from "./use-wake-word";
import { VoiceSession } from "./voice-session";
import type { WakeListener } from "./wake-listener";

const DOUBLE_ESCAPE_MS = 1000;
const TOGGLE_SHORTCUT = "mod+shift+space";

const SERVER_ERRORS: Record<string, VoiceErrorCode> = {
  key_refused: "key_refused",
  no_access: "no_access",
  rate_limited: "rate_limited",
  no_voice_model: "blocked",
  action_model_blocked: "blocked",
  endpoint_refused: "blocked",
};

function errorCode(error: unknown): VoiceErrorCode {
  if (axios.isAxiosError(error)) {
    return SERVER_ERRORS[error.response?.data?.detail?.code] ?? "failed";
  }
  if (error instanceof DOMException) {
    if (error.name === "NotAllowedError") return "mic_denied";
    if (error.name === "NotFoundError" || error.name === "NotReadableError") {
      return "no_microphone";
    }
  }
  return "failed";
}

/** The playground's voice mode and dictation come first: one microphone, one listener. */
const isHeld = () =>
  useVoiceStore.getState().isVoiceAssistantActive ||
  useVoiceControlStore.getState().dictating;

const { patch, reset, setDismissed } = useVoiceControlStore.getState();

/** Owns the conversation: it survives page changes and ends when the widget leaves. */
export function useVoiceControl() {
  const navigate = useCustomNavigate();
  const saveFlow = useSaveFlow();
  const applyFlow = useApplyFlowToCanvas();
  const { refreshAllModelInputs } = useRefreshModelInputs();
  const sessionId = useSessionManagerStore((state) => state.activeSessionId);
  const { sendMessage } = useSendMessage({ sessionId });

  const session = useRef<VoiceSession | null>(null);
  const deps = useRef<RunnerDeps>({} as RunnerDeps);
  deps.current = {
    navigate,
    saveFlow: () => saveFlow(),
    applyFlow,
    sendMessage: (inputValue) => sendMessage({ inputValue }),
    announce: (text) => session.current?.announce(text),
  };
  const runner = useRef<ToolRunner | null>(null);
  runner.current ??= new ToolRunner(() => deps.current);
  const refreshModels = useRef(refreshAllModelInputs);
  refreshModels.current = refreshAllModelInputs;

  const status = useVoiceControlStore((state) => state.status);
  const dictating = useVoiceControlStore((state) => state.dictating);
  const voiceModeActive = useVoiceStore(
    (state) => state.isVoiceAssistantActive,
  );
  const held = voiceModeActive || dictating;
  const dismissed = useVoiceControlStore((state) => state.dismissed);
  const wake = useRef<WakeListener | null>(null);
  /** The wake listener hears the sentence to its end; the voice model takes over after it. */
  const handingOver = useRef(false);

  const start = useCallback(async () => {
    if (useVoiceControlStore.getState().status !== "idle") return;
    if (!navigator.mediaDevices?.getUserMedia) {
      reset("insecure");
      return;
    }
    reset();
    setDismissed(false);
    patch({ status: "connecting" });
    let release: (() => void) | null = null;
    const next = new VoiceSession(
      runner.current as ToolRunner,
      () => {
        if (openFlowId()) {
          void refreshModels.current({ silent: true, origin: "load" });
        }
      },
      () => release?.(),
    );
    session.current = next;
    const listener = wake.current?.woke ? wake.current : null;
    wake.current = null;
    handingOver.current = !!listener;
    let microphone: MediaStream | null = null;
    try {
      release = await takeSession(!listener, () => next.end());
      if (!release) next.end();
      if (next.ended) {
        release?.();
        listener?.stop();
        return;
      }
      microphone = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true },
      });
      if (next.ended) {
        for (const track of microphone.getTracks()) track.stop();
        listener?.stop();
        return;
      }
      const { currentFlow } = useFlowStore.getState();
      if (listener || isHeld()) next.holdInput(microphone);
      await next.start(microphone, (offer, signal) =>
        createVoiceSession(
          offer,
          {
            path: window.location.pathname.slice(0, 300),
            ...(openFlowId() && {
              flow_id: currentFlow?.id,
              flow_name: currentFlow?.name.slice(0, 300),
            }),
          },
          useVoiceControlStore.getState().history,
          signal,
        ),
      );
      const command = await listener?.handOver();
      if (next.ended) return;
      handingOver.current = false;
      next.setInput({ enabled: !isHeld(), silent: isHeld() });
      if (command) next.type(command);
    } catch (error) {
      for (const track of microphone?.getTracks() ?? []) track.stop();
      listener?.stop();
      next.end(errorCode(error));
    }
  }, []);

  const end = useCallback(() => session.current?.end(), []);
  const stop = useCallback(() => session.current?.stop(), []);

  useEffect(() => {
    // The provider bills until it hears the end, so a closing tab says it.
    window.addEventListener("pagehide", end);
    return () => {
      window.removeEventListener("pagehide", end);
      end();
      patch({ history: [] });
    };
  }, [end]);

  const wakeUp = useCallback(() => void start(), [start]);
  useWakeWord(!dismissed, status === "idle" && !held, wake, wakeUp);

  useEffect(() => {
    if (status === "idle" || handingOver.current) return;
    session.current?.setInput({ enabled: !held, silent: held });
  }, [status, held]);

  useScreenNotes(status === "live", session);

  useHotkeys(
    TOGGLE_SHORTCUT,
    () => {
      if (useVoiceControlStore.getState().status === "idle") void start();
      else end();
    },
    { preventDefault: true, enableOnFormTags: true },
  );

  useEffect(() => {
    if (status !== "live") return;
    let lastEscape = Number.NEGATIVE_INFINITY;
    const onUserInput = (event: Event) => {
      if (!event.isTrusted) return;
      if (event instanceof KeyboardEvent && event.key === "Escape") {
        const now = performance.now();
        if (now - lastEscape < DOUBLE_ESCAPE_MS) stop();
        lastEscape = now;
        return;
      }
      const inWidget =
        event.target instanceof Element &&
        event.target.closest(`[${WIDGET_ATTRIBUTE}]`);
      if (inWidget || !useVoiceControlStore.getState().working) return;
      (runner.current as ToolRunner).personTookOver = true;
    };
    window.addEventListener("pointerdown", onUserInput, true);
    window.addEventListener("keydown", onUserInput, true);
    return () => {
      window.removeEventListener("pointerdown", onUserInput, true);
      window.removeEventListener("keydown", onUserInput, true);
    };
  }, [status, stop]);

  return {
    start,
    end,
    held,
    answerReview: useCallback(
      (approve: boolean) => void session.current?.answerReview(approve),
      [],
    ),
  };
}
