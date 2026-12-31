import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useVoiceControlStore } from "@/stores/voiceControlStore";
import {
  getSpeechRecognition,
  type SpeechRecognition,
  type SpeechRecognitionErrorEvent,
  type SpeechRecognitionEvent,
} from "@/utils/speech-recognition";

export type AudioRecordingState = "idle" | "recording" | "processing";

interface UseAudioRecordingOptions {
  onTranscriptionComplete: (transcribedText: string) => void;
  onError?: (error: string) => void;
}

interface UseAudioRecordingReturn {
  state: AudioRecordingState;
  startRecording: () => void;
  stopRecording: () => void;
  cancelRecording: () => void;
  isRecording: boolean;
  isSupported: boolean;
}

export function useAudioRecording({
  onTranscriptionComplete,
  onError,
}: UseAudioRecordingOptions): UseAudioRecordingReturn {
  const { t } = useTranslation();
  const [state, setState] = useState<AudioRecordingState>("idle");
  const recognitionRef = useRef<SpeechRecognition | null>(null);
  const transcriptRef = useRef<string>("");
  const isActiveRef = useRef<boolean>(false);

  // The voice assistant stops listening while the person dictates.
  useEffect(() => {
    const { patch } = useVoiceControlStore.getState();
    patch({ dictating: state === "recording" });
    return () => patch({ dictating: false });
  }, [state]);

  // `stop` and not `abort`: what was said still reaches the draft.
  useEffect(() => () => recognitionRef.current?.stop(), []);

  const SpeechRecognitionClass = getSpeechRecognition();
  const isSupported = !!SpeechRecognitionClass;

  const startRecording = useCallback(() => {
    if (!SpeechRecognitionClass) {
      onError?.(t("chat.speechRecognitionNotSupported"));
      return;
    }

    try {
      const recognition = new SpeechRecognitionClass();
      recognitionRef.current = recognition;
      transcriptRef.current = "";
      isActiveRef.current = true;

      // Configure speech recognition
      recognition.continuous = true;
      recognition.interimResults = true;
      recognition.lang = navigator.language || "en-US";

      recognition.onstart = () => {
        setState("recording");
      };

      recognition.onresult = (event: SpeechRecognitionEvent) => {
        let finalTranscript = "";

        for (let i = event.resultIndex; i < event.results.length; i++) {
          const transcript = event.results[i][0].transcript;
          if (event.results[i].isFinal) {
            finalTranscript += transcript;
          }
        }

        // Accumulate final transcripts
        if (finalTranscript) {
          transcriptRef.current += finalTranscript;
        }
      };

      recognition.onerror = (event: SpeechRecognitionErrorEvent) => {
        isActiveRef.current = false;
        recognitionRef.current = null;
        setState("idle");

        switch (event.error) {
          case "not-allowed":
            onError?.(t("chat.microphoneAccessDenied"));
            break;
          case "no-speech":
            // Don't show error for no-speech, just reset
            break;
          case "audio-capture":
            onError?.(t("chat.noMicrophoneFound"));
            break;
          case "network":
            onError?.(t("chat.speechRecognitionNetworkError"));
            break;
          case "aborted":
            // User cancelled, no error needed
            break;
          default:
            onError?.(t("chat.speechRecognitionError", { error: event.error }));
        }
      };

      recognition.onend = () => {
        const wasActive = isActiveRef.current;
        isActiveRef.current = false;
        recognitionRef.current = null;

        if (wasActive) {
          const finalText = transcriptRef.current.trim();
          if (finalText) {
            onTranscriptionComplete(finalText);
          } else {
            onError?.(t("chat.noSpeechDetected"));
          }
        }

        setState("idle");
      };

      recognition.start();
    } catch (error) {
      isActiveRef.current = false;
      setState("idle");
      onError?.(t("chat.failedToStartSpeechRecognition"));
    }
  }, [SpeechRecognitionClass, onTranscriptionComplete, onError]);

  const stopRecording = useCallback(() => {
    if (recognitionRef.current && isActiveRef.current) {
      setState("processing");
      recognitionRef.current.stop();
    }
  }, []);

  const cancelRecording = useCallback(() => {
    isActiveRef.current = false;
    if (recognitionRef.current) {
      recognitionRef.current.abort();
      recognitionRef.current = null;
    }
    transcriptRef.current = "";
    setState("idle");
  }, []);

  return {
    state,
    startRecording,
    stopRecording,
    cancelRecording,
    isRecording: state === "recording",
    isSupported,
  };
}
