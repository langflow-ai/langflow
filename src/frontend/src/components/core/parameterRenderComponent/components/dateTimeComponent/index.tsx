import { useEffect, useId, useState } from "react";
import {
  type DayPickerLocale,
  de,
  enUS,
  es,
  faIR,
  fr,
  ja,
  ko,
  ptBR,
  tr,
  zhCN,
} from "react-day-picker/locale";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Calendar } from "@/components/ui/calendar";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { cn } from "@/utils/utils";
import type { InputProps } from "../../types";
import { TimeOfDayField } from "../timeOfDayComponent/TimeOfDayField";

const calendarLocales: Record<string, DayPickerLocale> = {
  de,
  en: enUS,
  es,
  fa: faIR,
  fr,
  ja,
  ko,
  pt: ptBR,
  tr,
  "zh-Hans": zhCN,
};

const DATE_TIME = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/;

const split = (value: unknown): { date: string; time: string } => {
  const match = typeof value === "string" ? DATE_TIME.exec(value) : null;
  return match ? { date: match[1], time: match[2] } : { date: "", time: "" };
};

// `YYYY-MM-DD` is read and written with local date parts: `new Date("YYYY-MM-DD")`
// parses as UTC midnight and shows the previous day west of UTC.
const toDate = (date: string): Date | undefined => {
  const [year, month, day] = date.split("-").map(Number);
  return year && month && day ? new Date(year, month - 1, day) : undefined;
};

const toDateValue = (date: Date): string =>
  [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, "0"),
    String(date.getDate()).padStart(2, "0"),
  ].join("-");

/** A local date and time, saved as `YYYY-MM-DDTHH:MM`; the time shows in the reader's clock. */
export default function DateTimeComponent({
  id,
  value,
  handleOnNewValue,
  disabled,
  editNode = false,
  ariaLabelledBy,
}: InputProps<string>): JSX.Element {
  const { t, i18n } = useTranslation();
  const [parts, setParts] = useState(() => split(value));
  const [calendarOpen, setCalendarOpen] = useState(false);
  const dateLabelId = useId();
  const dateValueId = useId();

  useEffect(() => {
    setParts(split(value));
  }, [value]);

  const update = (next: { date: string; time: string }) => {
    setParts(next);
    // Saved only once both halves are set; until then the old moment stands.
    if (next.date && next.time) {
      handleOnNewValue({ value: `${next.date}T${next.time}` });
    } else if (!next.date && !next.time) {
      handleOnNewValue({ value: "" });
    }
  };

  const selected = toDate(parts.date);

  return (
    <div
      className="flex w-full items-start gap-2"
      role="group"
      aria-labelledby={ariaLabelledBy}
    >
      <Popover open={calendarOpen} onOpenChange={setCalendarOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            disabled={disabled}
            aria-labelledby={`${dateLabelId} ${dateValueId}`}
            data-testid={`${id}_date`}
            data-value={parts.date}
            className={cn(
              "nodrag primary-input flex w-full items-center justify-between gap-2",
              editNode && "input-edit-node",
            )}
          >
            <span id={dateLabelId} className="sr-only">
              {t("timeOfDay.date")}
            </span>
            <span
              id={dateValueId}
              className={cn(
                "truncate",
                selected ? "text-primary" : "text-placeholder-foreground",
              )}
            >
              {selected
                ? selected.toLocaleDateString(i18n.language, {
                    dateStyle: "medium",
                    calendar: "gregory",
                  })
                : t("timeOfDay.pickDate")}
            </span>
            <ForwardedIconComponent
              name="Calendar"
              aria-hidden="true"
              className="h-4 w-4 shrink-0 text-muted-foreground"
            />
          </button>
        </PopoverTrigger>
        <PopoverContent className="w-auto p-0" align="start">
          <Calendar
            mode="single"
            locale={calendarLocales[i18n.language]}
            selected={selected}
            defaultMonth={selected}
            onSelect={(date) => {
              // Clicking the selected day again must keep the saved date visible.
              if (date) update({ ...parts, date: toDateValue(date) });
              setCalendarOpen(false);
            }}
            autoFocus
          />
        </PopoverContent>
      </Popover>
      <TimeOfDayField
        value={parts.time}
        onChange={(time) => update({ ...parts, time })}
        disabled={disabled}
        editNode={editNode}
        ariaLabel={t("timeOfDay.time")}
        dataTestId={`${id}_time`}
      />
    </div>
  );
}
