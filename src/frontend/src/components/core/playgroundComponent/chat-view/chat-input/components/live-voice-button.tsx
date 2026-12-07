import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { Button } from "@/components/ui/button";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useSessionManagerStore } from "@/stores/sessionManagerStore";
import { cn } from "@/utils/utils";
import { type LiveVoiceState, useLiveVoice } from "../hooks/use-live-voice";

const STATE_LABEL_KEY: Record<Exclude<LiveVoiceState, "idle">, string> = {
  connecting: "chat.liveVoiceConnecting",
  listening: "chat.liveVoiceListening",
  thinking: "chat.liveVoiceThinking",
  speaking: "chat.liveVoiceSpeaking",
};

// The Langflow logo's three parallel lines as one smooth wave drawn three times.
// The wave flows and grows with how loud the call is; the copies never cross.
const LOGO_COLORS = ["#F480FF", "#FF3276", "#7528FC"];
const LINE_GAP = 5;
const VIEW_WIDTH = 240;
const VIEW_HEIGHT = 40;
const WAVE_POINTS = 24;
const WAVE_CYCLES = 1.5;
// Wave height in view units: a calm ripple when quiet, tall when someone talks.
const QUIET_HEIGHT = 1.5;
const LOUD_HEIGHT = 10;
// Radians per frame the wave flows sideways: faster when louder.
const QUIET_FLOW = 0.008;
const LOUD_FLOW = 0.03;

// A Gemini-style light under the lines that follows how loud the call is.
const GLOW_GRADIENT =
  "radial-gradient(ellipse 80% 110% at 50% 100%, #F480FF 0%, #FF3276 30%, #7528FCcc 55%, transparent 80%)";
// How much each animation frame moves toward the new loudness: lower is smoother.
// The glow follows speech closely; the wave follows it slowly, so it swells and
// settles instead of twitching on every syllable.
const GLOW_EASING = 0.15;
const WAVE_EASING = 0.03;

/** A smooth curve through a sine tapered to nothing at both ends (Catmull-Rom to Bézier). */
const wavePath = (height: number, phase: number) => {
  const points = Array.from({ length: WAVE_POINTS + 1 }, (_, i) => {
    const t = i / WAVE_POINTS;
    const y =
      VIEW_HEIGHT / 2 +
      height *
        Math.sin(Math.PI * t) *
        Math.sin(2 * Math.PI * WAVE_CYCLES * t + phase);
    return [t * VIEW_WIDTH, y] as const;
  });
  const at = (i: number) => points[Math.max(0, Math.min(points.length - 1, i))];
  let d = `M${points[0][0]} ${points[0][1].toFixed(2)}`;
  for (let i = 0; i < points.length - 1; i++) {
    const [p0, p1, p2, p3] = [at(i - 1), at(i), at(i + 1), at(i + 2)];
    d += ` C${(p1[0] + (p2[0] - p0[0]) / 6).toFixed(2)} ${(p1[1] + (p2[1] - p0[1]) / 6).toFixed(2)} ${(p2[0] - (p3[0] - p1[0]) / 6).toFixed(2)} ${(p2[1] - (p3[1] - p1[1]) / 6).toFixed(2)} ${p2[0]} ${p2[1].toFixed(2)}`;
  }
  return d;
};

/** The pill's moving layers: the glow, then the three lines on top. */
function CallVisual({ getLevel }: { getLevel: () => number }) {
  const glowRef = useRef<HTMLDivElement>(null);
  const linesRef = useRef<SVGGElement>(null);
  useEffect(() => {
    let frame = 0;
    let glowLevel = 0;
    let waveLevel = 0;
    let phase = 0;
    const tick = () => {
      const level = getLevel();
      glowLevel += (level - glowLevel) * GLOW_EASING;
      waveLevel += (level - waveLevel) * WAVE_EASING;
      phase += QUIET_FLOW + (LOUD_FLOW - QUIET_FLOW) * waveLevel;
      // Set on the elements directly: 60 React renders a second would be waste.
      const glow = glowRef.current;
      if (glow) {
        glow.style.opacity = String(0.55 + glowLevel * 0.45);
        glow.style.transform = `scaleY(${0.6 + glowLevel * 0.8})`;
      }
      const d = wavePath(
        QUIET_HEIGHT + (LOUD_HEIGHT - QUIET_HEIGHT) * waveLevel,
        phase,
      );
      linesRef.current
        ?.querySelectorAll("path")
        .forEach((path) => path.setAttribute("d", d));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [getLevel]);
  return (
    <>
      <div
        ref={glowRef}
        className="absolute inset-0 origin-bottom blur-sm"
        style={{ background: GLOW_GRADIENT, opacity: 0.55 }}
        data-testid="live-voice-glow"
      />
      <svg
        className="absolute inset-0 h-full w-full"
        viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        <g ref={linesRef}>
          {LOGO_COLORS.map((color, index) => (
            <path
              key={color}
              d={wavePath(QUIET_HEIGHT, 0)}
              transform={`translate(0 ${(index - 1) * LINE_GAP})`}
              fill="none"
              stroke={color}
              strokeWidth={2}
              strokeLinecap="round"
              vectorEffect="non-scaling-stroke"
            />
          ))}
        </g>
      </svg>
    </>
  );
}

const TELEPROMPTER_FADE = {
  maskImage: "linear-gradient(to bottom, transparent, black 40%)",
  WebkitMaskImage: "linear-gradient(to bottom, transparent, black 40%)",
};

const LiveVoiceButton = ({ isBuilding }: { isBuilding: boolean }) => {
  const { t } = useTranslation();
  const flowId = useFlowsManagerStore((state) => state.currentFlowId);
  // Only a flow built for calls (it has a Voice Input node) gets the live voice button.
  const isVoiceFlow = useFlowStore((state) =>
    state.nodes.some((node) => node.data?.type === "VoiceInput"),
  );
  const sessionId = useSessionManagerStore((s) => s.activeSessionId);
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const supported =
    typeof RTCPeerConnection !== "undefined" &&
    !!navigator.mediaDevices?.getUserMedia;

  const {
    state,
    caption,
    captionSpeaker,
    muted,
    start,
    stop,
    toggleMute,
    getLevel,
  } = useLiveVoice({
    flowId,
    sessionId,
    onError: (message) =>
      setErrorData({ title: t("chat.liveVoiceError"), list: [message] }),
  });
  const active = state !== "idle";
  const tooltip = !supported
    ? t("chat.voiceInputNotSupported")
    : active
      ? t("chat.liveVoiceEnd")
      : t("chat.liveVoice");

  if (!isVoiceFlow) return null;

  return (
    <>
      <ShadTooltip styleClasses="z-50" side="top" content={tooltip}>
        <div>
          <Button
            disabled={!supported || (isBuilding && !active)}
            className={cn(
              "flex h-7 w-7 items-center justify-center px-0 transition-all duration-200",
              active
                ? "text-primary"
                : "text-muted-foreground hover:text-primary",
              !supported && "cursor-not-allowed opacity-50",
            )}
            onClick={(e) => {
              e.stopPropagation();
              if (active) stop();
              else void start();
            }}
            unstyled
            data-testid="live-voice-button"
            aria-label={tooltip}
            aria-pressed={active}
          >
            <ForwardedIconComponent
              className="h-[18px] w-[18px]"
              name="AudioLines"
            />
          </Button>
        </div>
      </ShadTooltip>

      {active && (
        // Covers the chat input while the call is up, like a phone's call bar:
        // mute on the left, the voice in the middle, hang up on the right.
        <div
          className="absolute inset-0 z-20 flex flex-col justify-end gap-2 rounded-md border border-control bg-background p-3"
          data-testid="live-voice-bar"
          role="status"
          aria-live="polite"
        >
          {caption && (
            // Teleprompter: the box keeps two lines and pins the text to its
            // bottom, so new words push older lines up and out under a fade.
            <div
              className="flex h-10 flex-col justify-end overflow-hidden"
              style={TELEPROMPTER_FADE}
              data-testid="live-voice-caption"
            >
              <p
                className={cn(
                  "text-center text-xs leading-5",
                  // Plain and neutral: only the pill carries color.
                  captionSpeaker === "agent"
                    ? "font-semibold text-foreground"
                    : "italic text-muted-foreground",
                )}
                data-speaker={captionSpeaker}
              >
                {caption}
              </p>
            </div>
          )}
          <div className="flex items-center justify-center gap-3">
            <Button
              unstyled
              onClick={toggleMute}
              className={cn(
                "flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-border",
                muted
                  ? "bg-destructive text-destructive-foreground"
                  : "bg-muted text-foreground hover:bg-accent",
              )}
              aria-label={t(
                muted ? "chat.liveVoiceUnmute" : "chat.liveVoiceMute",
              )}
              aria-pressed={muted}
              data-testid="live-voice-mute"
            >
              <ForwardedIconComponent
                name={muted ? "MicOff" : "Mic"}
                className="h-4 w-4"
              />
            </Button>
            <div
              className="relative flex h-10 max-w-64 flex-1 items-center justify-center overflow-hidden rounded-full border border-white/10 bg-[#0b0a12] shadow-inner"
              data-testid="live-voice-pill"
            >
              <CallVisual getLevel={getLevel} />
              <span className="relative text-xs font-medium text-white/90">
                {t(STATE_LABEL_KEY[state])}
              </span>
            </div>
            <Button
              unstyled
              onClick={stop}
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-border bg-muted text-foreground hover:bg-destructive hover:text-destructive-foreground"
              aria-label={t("chat.liveVoiceEnd")}
              data-testid="live-voice-end"
            >
              <ForwardedIconComponent name="X" className="h-4 w-4" />
            </Button>
          </div>
        </div>
      )}
    </>
  );
};

export default LiveVoiceButton;
