import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import useAlertStore from "@/stores/alertStore";
import { useVoiceClipStore } from "./voice-clip-store";

/** Voice Input node body: record the caller's words once, replay them, and Run sends them. */
export function VoiceClipRecorder({ nodeId }: { nodeId: string }) {
  const { t } = useTranslation();
  const clip = useVoiceClipStore((state) => state.clips[nodeId]);
  const setClip = useVoiceClipStore((state) => state.setClip);
  const [recording, setRecording] = useState(false);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const clipUrl = clip ?? "";
  // Leaving the canvas mid-recording releases the microphone.
  useEffect(() => () => recorderRef.current?.stop(), []);

  const start = async () => {
    try {
      const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
      const recorder = new MediaRecorder(mic);
      const chunks: Blob[] = [];
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunks.push(e.data);
      };
      recorder.onstop = () => {
        mic.getTracks().forEach((track) => track.stop());
        recorderRef.current = null;
        setRecording(false);
        if (chunks.length) {
          void setClip(nodeId, new Blob(chunks, { type: recorder.mimeType }));
        }
      };
      recorderRef.current = recorder;
      recorder.start();
      setRecording(true);
    } catch (error) {
      useAlertStore.getState().setErrorData({
        title: t("voiceClip.micBlocked"),
        list: [error instanceof Error ? error.message : String(error)],
      });
    }
  };

  return (
    <div
      className="flex flex-col gap-2 border-t px-4 py-3"
      data-testid="voice-clip-recorder"
    >
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          variant={recording ? "destructive" : "outline"}
          onClick={() => (recording ? recorderRef.current?.stop() : start())}
          data-testid="voice-clip-record"
        >
          <ForwardedIconComponent
            name={recording ? "Square" : "Mic"}
            className="h-4 w-4"
          />
          {recording
            ? t("voiceClip.stop")
            : clip
              ? t("voiceClip.recordAgain")
              : t("voiceClip.record")}
        </Button>
        {clip && !recording && (
          <Button
            size="sm"
            variant="ghost"
            onClick={() => void setClip(nodeId, null)}
            aria-label={t("voiceClip.clear")}
            data-testid="voice-clip-clear"
          >
            <ForwardedIconComponent name="Trash2" className="h-4 w-4" />
          </Button>
        )}
      </div>
      {clipUrl && !recording && (
        // biome-ignore lint/a11y/useMediaCaption: a voice recording has no caption track
        <audio controls src={clipUrl} className="h-8 w-full" />
      )}
      <p className="text-xs text-muted-foreground">
        {clip ? t("voiceClip.runHint") : t("voiceClip.recordHint")}
      </p>
    </div>
  );
}

/** Voice Output node body: the voice model's spoken reply from the last canvas run. */
export function VoiceReplyPlayer({ nodeId }: { nodeId: string }) {
  const { t } = useTranslation();
  const reply = useVoiceClipStore((state) => state.replies[nodeId]);
  if (!reply) return null;
  return (
    <div
      className="flex flex-col gap-2 border-t px-4 py-3"
      data-testid="voice-reply-player"
    >
      <p className="text-xs text-muted-foreground">{t("voiceClip.reply")}</p>
      {/* biome-ignore lint/a11y/useMediaCaption: the reply's text is on the node's output */}
      <audio controls src={reply} className="h-8 w-full" />
    </div>
  );
}
