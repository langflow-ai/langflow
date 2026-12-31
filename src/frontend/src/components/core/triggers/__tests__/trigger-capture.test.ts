import type { TriggerCaptureRead } from "@/controllers/API/queries/triggers";
import {
  CAPTURE_OUTCOME_SHOWN_MS,
  captureEndReasonOf,
  captureMinutesOf,
  captureStateOf,
  formatCountdown,
  isCaptureStranded,
  isRecentCaptureOutcome,
  openCaptureOf,
} from "../helpers/trigger-capture";

const NOW = Date.parse("2026-12-09T10:00:00Z");
const listening = {
  state: "listening" as const,
  started_at: "2026-12-09T09:55:00Z",
  expires_at: "2026-12-09T10:05:00Z",
};

describe("captureStateOf", () => {
  it("keeps an open window listening until it expires", () => {
    expect(captureStateOf(listening, NOW)).toBe("listening");
  });

  it("reads a window past its expiry as timed out before the server says so", () => {
    expect(captureStateOf(listening, Date.parse("2026-12-09T10:05:00Z"))).toBe(
      "timed_out",
    );
  });

  it("passes an ended state through", () => {
    expect(captureStateOf({ ...listening, state: "captured" }, NOW)).toBe(
      "captured",
    );
  });
});

describe("openCaptureOf", () => {
  it("returns the capture only while it listens", () => {
    const capture = { ...listening, id: "cap-1" };

    expect(openCaptureOf({ capture, state: "active" } as never, NOW)).toBe(
      capture,
    );
    expect(
      openCaptureOf(
        { capture, state: "active" } as never,
        Date.parse("2026-12-09T11:00:00Z"),
      ),
    ).toBeNull();
    expect(openCaptureOf({ capture: null, state: "active" }, NOW)).toBeNull();
    expect(openCaptureOf({ state: "active" }, NOW)).toBeNull();
  });

  it("returns null once the trigger leaves active, before the server ends the window", () => {
    const capture = { ...listening, id: "cap-1" };

    for (const state of ["paused", "error", "needs_reconnect"] as const) {
      expect(openCaptureOf({ capture, state } as never, NOW)).toBeNull();
    }
  });
});

describe("isCaptureStranded", () => {
  const capture = { ...listening, id: "cap-1" };

  it("flags an open window on a trigger that is no longer on", () => {
    expect(isCaptureStranded({ capture, state: "paused" } as never, NOW)).toBe(
      true,
    );
  });

  it("leaves an open window on an active trigger, and any ended window, alone", () => {
    expect(isCaptureStranded({ capture, state: "active" } as never, NOW)).toBe(
      false,
    );
    expect(
      isCaptureStranded(
        {
          capture: { ...capture, state: "canceled" },
          state: "paused",
        } as never,
        NOW,
      ),
    ).toBe(false);
    expect(
      isCaptureStranded(
        { capture, state: "paused" } as never,
        Date.parse("2026-12-09T10:05:00Z"),
      ),
    ).toBe(false);
    expect(isCaptureStranded({ capture: null, state: "paused" }, NOW)).toBe(
      false,
    );
  });
});

describe("isCaptureStranded for a sample-only window", () => {
  const capture: TriggerCaptureRead = {
    ...listening,
    id: "cap-1",
    trigger_id: "trg-1",
    mode: "sample_only",
    ended_at: null,
    event_id: null,
    end_reason: null,
    started_by_user_id: null,
  };

  it("waits while the push source it armed is still subscribing", () => {
    expect(isCaptureStranded({ capture, state: "pending" }, NOW)).toBe(false);
    expect(
      isCaptureStranded({ capture, state: "pending", last_error: null }, NOW),
    ).toBe(false);
  });

  it("is stranded once the subscription failed or the owner paused it", () => {
    expect(
      isCaptureStranded(
        { capture, state: "pending", last_error: "Source activation failed." },
        NOW,
      ),
    ).toBe(true);
    expect(isCaptureStranded({ capture, state: "paused" }, NOW)).toBe(true);
  });

  it("does not excuse an observe window on a pending trigger", () => {
    expect(
      isCaptureStranded(
        { capture: { ...capture, mode: "observe" }, state: "pending" },
        NOW,
      ),
    ).toBe(true);
  });
});

describe("isRecentCaptureOutcome", () => {
  it("keeps an outcome for an hour after the window ended", () => {
    const ended = { ...listening, ended_at: "2026-12-09T09:30:00Z" };

    expect(isRecentCaptureOutcome(ended, NOW)).toBe(true);
    expect(
      isRecentCaptureOutcome(
        ended,
        Date.parse("2026-12-09T09:30:00Z") + CAPTURE_OUTCOME_SHOWN_MS,
      ),
    ).toBe(false);
  });

  it("drops an outcome from days ago", () => {
    expect(
      isRecentCaptureOutcome(
        { ...listening, ended_at: "2026-12-02T10:00:00Z" },
        NOW,
      ),
    ).toBe(false);
  });

  it("dates a window the browser reads as timed out from its expiry", () => {
    expect(isRecentCaptureOutcome({ ...listening, ended_at: null }, NOW)).toBe(
      true,
    );
    expect(
      isRecentCaptureOutcome(
        {
          ended_at: null,
          expires_at: "2026-12-09T08:00:00Z",
        },
        NOW,
      ),
    ).toBe(false);
  });
});

describe("formatCountdown", () => {
  it.each([
    [581_000, "9:41"],
    [60_000, "1:00"],
    [59_001, "1:00"],
    [9_000, "0:09"],
    [0, "0:00"],
    [-5_000, "0:00"],
  ])("formats %d ms as %s", (milliseconds, text) => {
    expect(formatCountdown(milliseconds)).toBe(text);
  });
});

describe("captureMinutesOf", () => {
  it("rounds the window to whole minutes, at least one", () => {
    expect(captureMinutesOf(listening)).toBe(10);
    expect(
      captureMinutesOf({
        started_at: "2026-12-09T09:59:50Z",
        expires_at: "2026-12-09T10:00:00Z",
      }),
    ).toBe(1);
  });

  it("assumes the server's default when the start time is missing", () => {
    expect(
      captureMinutesOf({ started_at: null, expires_at: listening.expires_at }),
    ).toBe(10);
  });
});

describe("captureEndReasonOf", () => {
  it("keeps a trigger state reason the catalog words", () => {
    expect(captureEndReasonOf({ end_reason: "needs_reconnect" })).toBe(
      "needs_reconnect",
    );
  });

  it("drops anything else", () => {
    expect(captureEndReasonOf({ end_reason: "canceled" })).toBeNull();
    expect(captureEndReasonOf({ end_reason: "<b>x</b>" })).toBeNull();
    expect(captureEndReasonOf({ end_reason: null })).toBeNull();
  });
});
