/**
 * The schedule builder's model: a handful of frequencies people actually pick,
 * each round-tripping to a five-field cron. Anything else stays "custom" and is
 * shown as the raw expression.
 */

export type Frequency =
  | "hourly"
  | "daily"
  | "weekdays"
  | "weekly"
  | "monthly"
  | "custom";

export interface ScheduleSpec {
  frequency: Frequency;
  /** "HH:MM" for daily/weekdays/weekly/monthly. */
  time: string;
  /** Minute past the hour for hourly. */
  minute: number;
  /** 0 (Sunday) – 6 (Saturday) for weekly. */
  weekday: number;
  /** 1 – 28 for monthly (29–31 skip short months). */
  monthDay: number;
  /** Raw expression for custom. */
  cron: string;
}

export const DEFAULT_SPEC: ScheduleSpec = {
  frequency: "weekdays",
  time: "09:00",
  minute: 0,
  weekday: 1,
  monthDay: 1,
  cron: "0 9 * * 1-5",
};

const pad = (value: number) => String(value).padStart(2, "0");

function splitTime(time: string): [number, number] {
  const [hours, minutes] = time.split(":").map((part) => Number(part));
  return [
    Number.isFinite(hours) ? Math.min(Math.max(hours, 0), 23) : 9,
    Number.isFinite(minutes) ? Math.min(Math.max(minutes, 0), 59) : 0,
  ];
}

export function specToCron(spec: ScheduleSpec): string {
  const [hours, minutes] = splitTime(spec.time);
  switch (spec.frequency) {
    case "hourly":
      return `${Math.min(Math.max(spec.minute, 0), 59)} * * * *`;
    case "daily":
      return `${minutes} ${hours} * * *`;
    case "weekdays":
      return `${minutes} ${hours} * * 1-5`;
    case "weekly":
      return `${minutes} ${hours} * * ${spec.weekday}`;
    case "monthly":
      return `${minutes} ${hours} ${spec.monthDay} * *`;
    case "custom":
      return spec.cron.trim().split(/\s+/).join(" ");
  }
}

const INT = /^\d+$/;

/** Best-effort inverse of specToCron; unknown shapes come back as custom. */
export function cronToSpec(cron: string): ScheduleSpec {
  const normalized = cron.trim().split(/\s+/).join(" ");
  const fields = normalized.split(" ");
  const base = {
    ...DEFAULT_SPEC,
    frequency: "custom" as Frequency,
    cron: normalized,
  };
  if (fields.length !== 5) return base;
  const [minute, hour, dayOfMonth, month, dayOfWeek] = fields;
  if (!INT.test(minute) || month !== "*") return base;
  const minuteValue = Number(minute);
  if (hour === "*" && dayOfMonth === "*" && dayOfWeek === "*") {
    return { ...base, frequency: "hourly", minute: minuteValue };
  }
  if (!INT.test(hour)) return base;
  const time = `${pad(Number(hour))}:${pad(minuteValue)}`;
  if (dayOfMonth === "*" && dayOfWeek === "*")
    return { ...base, frequency: "daily", time };
  if (dayOfMonth === "*" && dayOfWeek === "1-5")
    return { ...base, frequency: "weekdays", time };
  if (dayOfMonth === "*" && INT.test(dayOfWeek) && Number(dayOfWeek) <= 6) {
    return { ...base, frequency: "weekly", time, weekday: Number(dayOfWeek) };
  }
  if (dayOfWeek === "*" && INT.test(dayOfMonth) && Number(dayOfMonth) <= 28) {
    return {
      ...base,
      frequency: "monthly",
      time,
      monthDay: Number(dayOfMonth),
    };
  }
  return base;
}

type Translate = (key: string, options?: Record<string, unknown>) => string;

export function weekdayName(weekday: number, locale?: string): string {
  // 2023-01-01 was a Sunday, so day N of that week is weekday N.
  return new Date(Date.UTC(2023, 0, 1 + weekday)).toLocaleDateString(locale, {
    weekday: "long",
    timeZone: "UTC",
  });
}

/** "Weekdays at 09:00", "Every hour at :30", or the raw cron for custom shapes. */
export function describeCron(
  cron: string,
  t: Translate,
  locale?: string,
): string {
  const spec = cronToSpec(cron);
  switch (spec.frequency) {
    case "hourly":
      return t("scheduled.describe.hourly", { minute: pad(spec.minute) });
    case "daily":
      return t("scheduled.describe.daily", { time: spec.time });
    case "weekdays":
      return t("scheduled.describe.weekdays", { time: spec.time });
    case "weekly":
      return t("scheduled.describe.weekly", {
        day: weekdayName(spec.weekday, locale),
        time: spec.time,
      });
    case "monthly":
      return t("scheduled.describe.monthly", {
        day: spec.monthDay,
        time: spec.time,
      });
    case "custom":
      return t("scheduled.describe.custom", { cron: spec.cron });
  }
}

/** "in 3 hours" / "5 minutes ago", in the user's language. */
export function relativeTime(
  iso: string | null,
  locale?: string,
  now = Date.now(),
): string | null {
  if (!iso) return null;
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return null;
  const seconds = Math.round((then - now) / 1000);
  const format = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ["day", 86_400],
    ["hour", 3_600],
    ["minute", 60],
  ];
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size)
      return format.format(Math.round(seconds / size), unit);
  }
  return format.format(seconds, "second");
}
