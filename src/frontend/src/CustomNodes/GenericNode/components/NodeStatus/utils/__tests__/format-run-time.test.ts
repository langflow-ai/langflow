import { normalizeTimeString } from "../format-run-time";

describe("normalizeTimeString", () => {
  it.each([
    ["14 ms", "14ms"],
    ["2.5 seconds", "2.5s"],
    ["1 second", "1s"],
    ["1 minute, 30 seconds", "1.50m"],
  ])("reads a canvas build duration: %s", (input, expected) => {
    expect(normalizeTimeString(input)).toBe(expected);
  });

  // Runs started outside the canvas (webhooks, an agent's API run) report
  // their durations in a short form.
  it.each([
    ["2.5 s", "2.5s"],
    ["1.0 s", "1s"],
    ["1m 30.5s", "1.51m"],
  ])("reads an outside run's duration: %s", (input, expected) => {
    expect(normalizeTimeString(input)).toBe(expected);
  });

  it("gives nothing for a duration it cannot read", () => {
    expect(normalizeTimeString("soon")).toBeNull();
  });
});
