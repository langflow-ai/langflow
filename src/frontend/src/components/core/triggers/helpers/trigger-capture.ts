import type {
  TriggerCaptureRead,
  TriggerCaptureState,
  TriggerRead,
  TriggerStateReason,
} from "@/controllers/API/queries/triggers";
import { TRIGGER_STATE_REASONS } from "@/controllers/API/queries/triggers/types";
import { parseServerTime } from "./trigger-presentation";

/** The server's default listening window, used when a capture has no start time. */
const DEFAULT_CAPTURE_MINUTES = 10;

const STATE_REASONS: ReadonlySet<string> = new Set(TRIGGER_STATE_REASONS);

/**
 * The capture's state as the reader should see it at `now`. An open window
 * past its expiry has timed out, even before the next poll says so.
 */
export const captureStateOf = (
  capture: Pick<TriggerCaptureRead, "state" | "expires_at">,
  now: number,
): TriggerCaptureState => {
  if (capture.state !== "listening") return capture.state;
  const expires = parseServerTime(capture.expires_at);
  return expires !== null && now >= expires ? "timed_out" : "listening";
};

/** The trigger's capture while it is still listening at `now`, otherwise null. */
export const openCaptureOf = (
  trigger: Pick<TriggerRead, "capture">,
  now: number = Date.now(),
): TriggerCaptureRead | null =>
  trigger.capture && captureStateOf(trigger.capture, now) === "listening"
    ? trigger.capture
    : null;

/** Time left as `m:ss`, never below zero. */
export const formatCountdown = (milliseconds: number): string => {
  const seconds = Math.max(0, Math.ceil(milliseconds / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
};

/** How many whole minutes the window listened for, at least one. */
export const captureMinutesOf = (
  capture: Pick<TriggerCaptureRead, "started_at" | "expires_at">,
): number => {
  const start = parseServerTime(capture.started_at);
  const end = parseServerTime(capture.expires_at);
  if (start === null || end === null) return DEFAULT_CAPTURE_MINUTES;
  return Math.max(1, Math.round((end - start) / 60_000));
};

/**
 * The trigger state reason a failed capture ended with, when it is one the
 * catalog words; the reader then sees the same text as on the badge.
 */
export const captureEndReasonOf = (
  capture: Pick<TriggerCaptureRead, "end_reason">,
): TriggerStateReason | null =>
  capture.end_reason && STATE_REASONS.has(capture.end_reason)
    ? (capture.end_reason as TriggerStateReason)
    : null;
