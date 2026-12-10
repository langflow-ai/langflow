import {
  cronToSpec,
  DEFAULT_SPEC,
  describeCron,
  relativeTime,
  specToCron,
} from "../cron";

const t = (key: string, options?: Record<string, unknown>) =>
  `${key}${options ? ` ${JSON.stringify(options)}` : ""}`;

describe("cron builder", () => {
  it.each([
    [{ frequency: "hourly", minute: 30 }, "30 * * * *"],
    [{ frequency: "daily", time: "07:05" }, "5 7 * * *"],
    [{ frequency: "weekdays", time: "09:00" }, "0 9 * * 1-5"],
    [{ frequency: "weekly", time: "18:30", weekday: 5 }, "30 18 * * 5"],
    [{ frequency: "monthly", time: "08:00", monthDay: 1 }, "0 8 1 * *"],
    [{ frequency: "custom", cron: " */15  * * * * " }, "*/15 * * * *"],
  ] as const)("builds %j as %s and reads it back", (partial, cron) => {
    const spec = { ...DEFAULT_SPEC, ...partial };
    expect(specToCron(spec)).toBe(cron);
    const parsed = cronToSpec(cron);
    expect(parsed.frequency).toBe(partial.frequency);
    expect(specToCron(parsed)).toBe(cron);
  });

  it("keeps unusual expressions as custom", () => {
    expect(cronToSpec("0 9 * 1 *").frequency).toBe("custom");
    expect(cronToSpec("0 9 31 * *").frequency).toBe("custom");
    expect(cronToSpec("not a cron").frequency).toBe("custom");
  });

  it("describes common schedules in words", () => {
    expect(describeCron("0 9 * * 1-5", t)).toBe(
      'scheduled.describe.weekdays {"time":"09:00"}',
    );
    expect(describeCron("15 * * * *", t)).toBe(
      'scheduled.describe.hourly {"minute":"15"}',
    );
    expect(describeCron("0 9 * * 1", t, "en")).toBe(
      'scheduled.describe.weekly {"day":"Monday","time":"09:00"}',
    );
  });
});

describe("relativeTime", () => {
  const now = Date.parse("2026-11-15T12:00:00Z");
  it("formats future and past offsets", () => {
    expect(relativeTime("2026-11-15T15:00:00Z", "en", now)).toBe("in 3 hours");
    expect(relativeTime("2026-11-15T11:55:00Z", "en", now)).toBe(
      "5 minutes ago",
    );
    expect(relativeTime(null, "en", now)).toBeNull();
  });
});
