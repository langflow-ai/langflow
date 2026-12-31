import { useEffect, useRef } from "react";
import { useDarkStore } from "@/stores/darkStore";
import {
  useVoiceControlStore,
  type VoiceStatus,
} from "@/stores/voiceControlStore";
import { voiceLevel } from "./live-connection";
import { paintOrb, readOrbColors } from "./orb-painter";

const SIZE = 72;
const LOUD = 0.12;
/** Closed while it connects, open once it listens, half open asleep. */
const OPEN: Record<VoiceStatus, number> = {
  idle: 0.45,
  connecting: 0,
  live: 1,
};

/** Shows the whole state by moving. Asleep and settled, it uses no frames. */
export function VoiceOrb({ status }: { status: VoiceStatus }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const energy = useRef(0);
  const open = useRef(OPEN.idle);
  const dark = useDarkStore((state) => state.dark);

  useEffect(() => {
    const context = canvas.current?.getContext("2d");
    if (!canvas.current || !context) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    canvas.current.width = SIZE * ratio;
    canvas.current.height = SIZE * ratio;
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    const colors = readOrbColors(canvas.current);
    const target = status === "idle" ? 0 : 1;
    const paint = (level: number, time: number) =>
      paintOrb(context, SIZE, colors, {
        energy: energy.current,
        open: open.current,
        level,
        time,
      });

    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      energy.current = target;
      open.current = OPEN[status];
      paint(0, 1);
      return;
    }

    let frame = 0;
    let last = performance.now();
    let time = last / 1000;
    let level = 0;
    const draw = (now: number) => {
      const elapsed = Math.min(0.1, (now - last) / 1000);
      last = now;
      const { working } = useVoiceControlStore.getState();
      time += elapsed * (working ? 3 : 1);
      energy.current += (target - energy.current) * Math.min(1, elapsed * 6);
      open.current += (OPEN[status] - open.current) * Math.min(1, elapsed * 7);
      level +=
        (Math.min(1, voiceLevel.current / LOUD) - level) *
        Math.min(1, elapsed * 14);
      paint(level, time);
      const settled = status === "idle" && energy.current < 0.01;
      if (!settled) frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [status, dark]);

  return (
    <canvas
      ref={canvas}
      aria-hidden="true"
      className="h-full w-full rounded-full"
    />
  );
}
