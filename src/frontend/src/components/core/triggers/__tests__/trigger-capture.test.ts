import {
  captureEndReasonOf,
  captureMinutesOf,
  captureStateOf,
  formatCountdown,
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

    expect(openCaptureOf({ capture } as never, NOW)).toBe(capture);
    expect(
      openCaptureOf({ capture } as never, Date.parse("2026-12-09T11:00:00Z")),
    ).toBeNull();
    expect(openCaptureOf({ capture: null }, NOW)).toBeNull();
    expect(openCaptureOf({}, NOW)).toBeNull();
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
