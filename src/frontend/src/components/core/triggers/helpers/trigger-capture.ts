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

/**
 * Whether the trigger's capture is still open at `now` on a trigger that left
 * `active`. Such a window can no longer capture an event, and the maintenance
 * pass ends it as `failed` with the trigger's state reason, so the reader sees
 * that outcome now instead of "Listening". A sample-only window also waits
 * through `pending` with no error, while the push source it armed subscribes.
 */
export const isCaptureStranded = (
  trigger: Pick<TriggerRead, "capture" | "state"> &
    Partial<Pick<TriggerRead, "last_error">>,
  now: number,
): boolean =>
  trigger.state !== "active" &&
  !!trigger.capture &&
  !(
    trigger.capture.mode === "sample_only" &&
    trigger.state === "pending" &&
    !trigger.last_error
  ) &&
  captureStateOf(trigger.capture, now) === "listening";

/**
 * The trigger's capture while it is still listening at `now` and the trigger
 * is on, otherwise null.
 */
export const openCaptureOf = (
  trigger: Pick<TriggerRead, "capture" | "state">,
  now: number = Date.now(),
): TriggerCaptureRead | null =>
  trigger.capture &&
  trigger.state === "active" &&
  captureStateOf(trigger.capture, now) === "listening"
    ? trigger.capture
    : null;

/** How long the node body keeps a window's outcome after the window ended. */
export const CAPTURE_OUTCOME_SHOWN_MS = 60 * 60_000;

/**
 * Whether the window ended within `CAPTURE_OUTCOME_SHOWN_MS` of `now`. An
 * outcome older than that no longer describes what the builder is doing. A
 * window still open on the server, read as timed out on the browser's clock,
 * ended at its expiry.
 */
export const isRecentCaptureOutcome = (
  capture: Pick<TriggerCaptureRead, "ended_at" | "expires_at">,
  now: number,
): boolean => {
  const ended =
    parseServerTime(capture.ended_at) ?? parseServerTime(capture.expires_at);
  return ended !== null && now - ended < CAPTURE_OUTCOME_SHOWN_MS;
};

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
