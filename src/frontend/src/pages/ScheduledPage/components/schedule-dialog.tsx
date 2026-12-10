import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { useGetAgents } from "@/controllers/API/queries/agents";
import {
  type Schedule,
  useCreateSchedule,
  useUpdateSchedule,
} from "@/controllers/API/queries/schedules";
import useAlertStore from "@/stores/alertStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { cn } from "@/utils/utils";
import {
  cronToSpec,
  DEFAULT_SPEC,
  describeCron,
  type Frequency,
  type ScheduleSpec,
  specToCron,
  weekdayName,
} from "../helpers/cron";

const FREQUENCIES: Frequency[] = [
  "hourly",
  "daily",
  "weekdays",
  "weekly",
  "monthly",
  "custom",
];

const fieldClass =
  "w-full rounded-md border bg-background px-3 py-2 text-sm outline-none focus-visible:ring-1 focus-visible:ring-ring";

export const browserTimezone = () =>
  Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

function timezones(current: string): string[] {
  const supported = (
    Intl as unknown as { supportedValuesOf?: (key: string) => string[] }
  ).supportedValuesOf?.("timeZone");
  const zones = supported?.length ? [...supported] : ["UTC"];
  if (!zones.includes("UTC")) zones.unshift("UTC");
  if (!zones.includes(current)) zones.unshift(current);
  return zones;
}

function errorDetail(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })
    ?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => (item as { msg?: string })?.msg ?? JSON.stringify(item))
      .join("; ");
  }
  return error instanceof Error ? error.message : String(error);
}

interface ScheduleDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Editing an existing schedule; omit to create. */
  schedule?: Schedule | null;
  /** Preselect a flow when creating (e.g. from an agent card). */
  initialFlowId?: string;
}

export default function ScheduleDialog({
  open,
  onOpenChange,
  schedule,
  initialFlowId,
}: ScheduleDialogProps) {
  const { t, i18n } = useTranslation();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const flows = useFlowsManagerStore((state) => state.flows) ?? [];
  const { data: agents = [] } = useGetAgents({ includeHidden: true });
  const { mutate: createSchedule, isPending: creating } = useCreateSchedule();
  const { mutate: updateSchedule, isPending: updating } = useUpdateSchedule();

  const [flowId, setFlowId] = useState("");
  const [spec, setSpec] = useState<ScheduleSpec>(DEFAULT_SPEC);
  const [timezone, setTimezone] = useState(browserTimezone);
  const [message, setMessage] = useState("");
  const [enabled, setEnabled] = useState(true);

  useEffect(() => {
    if (!open) return;
    if (schedule) {
      setFlowId(schedule.flow_id);
      setSpec(cronToSpec(schedule.cron));
      setTimezone(schedule.timezone);
      setMessage(schedule.input_value);
      setEnabled(schedule.enabled);
    } else {
      setFlowId(initialFlowId ?? agents[0]?.id ?? "");
      setSpec(DEFAULT_SPEC);
      setTimezone(browserTimezone());
      setMessage("");
      setEnabled(true);
    }
  }, [open, schedule, initialFlowId]);

  const agentIds = useMemo(() => new Set(agents.map((a) => a.id)), [agents]);
  const otherFlows = flows.filter(
    (flow) => !flow.is_component && !agentIds.has(flow.id),
  );
  const cron = specToCron(spec);
  const zones = useMemo(() => timezones(timezone), [timezone]);
  const update = (patch: Partial<ScheduleSpec>) =>
    setSpec((current) => ({ ...current, ...patch }));

  const handleSave = () => {
    const onError = (error: unknown) =>
      setErrorData({
        title: t("scheduled.saveError"),
        list: [errorDetail(error)],
      });
    const onSuccess = () => onOpenChange(false);
    if (schedule) {
      updateSchedule(
        {
          id: schedule.id,
          changes: { cron, timezone, input_value: message, enabled },
        },
        { onSuccess, onError },
      );
    } else {
      createSchedule(
        { flow_id: flowId, cron, timezone, input_value: message, enabled },
        { onSuccess, onError },
      );
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="schedule-dialog">
        <DialogHeader>
          <DialogTitle>
            {schedule ? t("scheduled.editTitle") : t("scheduled.newTitle")}
          </DialogTitle>
          <DialogDescription>
            {t("scheduled.dialogDescription")}
          </DialogDescription>
        </DialogHeader>

        <div className="flex max-h-[62vh] flex-col gap-4 overflow-y-auto pr-1">
          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-medium text-muted-foreground">
              {t("scheduled.whatRuns")}
            </span>
            <select
              className={fieldClass}
              value={flowId}
              disabled={!!schedule}
              onChange={(event) => setFlowId(event.target.value)}
              data-testid="schedule-dialog-flow"
            >
              <option value="" disabled>
                {t("scheduled.pickFlow")}
              </option>
              {agents.length > 0 && (
                <optgroup label={t("shell.agents")}>
                  {agents.map((agent) => (
                    <option key={agent.id} value={agent.id}>
                      {agent.display_name}
                    </option>
                  ))}
                </optgroup>
              )}
              {otherFlows.length > 0 && (
                <optgroup label={t("scheduled.otherFlows")}>
                  {otherFlows.map((flow) => (
                    <option key={flow.id} value={flow.id}>
                      {flow.name}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </label>

          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1.5 text-xs font-medium text-muted-foreground">
              {t("scheduled.when")}
            </legend>
            <div className="flex flex-wrap gap-1.5">
              {FREQUENCIES.map((frequency) => (
                <button
                  key={frequency}
                  type="button"
                  onClick={() =>
                    update(
                      frequency === "custom"
                        ? { frequency, cron }
                        : { frequency },
                    )
                  }
                  aria-pressed={spec.frequency === frequency}
                  className={cn(
                    "rounded-full border px-3 py-1 text-sm transition-colors hover:bg-muted",
                    spec.frequency === frequency &&
                      "border-primary bg-primary text-primary-foreground hover:bg-primary",
                  )}
                  data-testid={`schedule-dialog-frequency-${frequency}`}
                >
                  {t(`scheduled.frequency.${frequency}`)}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {spec.frequency === "hourly" && (
                <label className="flex items-center gap-2 text-sm">
                  {t("scheduled.atMinute")}
                  <input
                    type="number"
                    min={0}
                    max={59}
                    value={spec.minute}
                    onChange={(event) =>
                      update({ minute: Number(event.target.value) })
                    }
                    className={cn(fieldClass, "w-20")}
                  />
                </label>
              )}
              {spec.frequency === "weekly" && (
                <select
                  className={cn(fieldClass, "w-auto")}
                  value={spec.weekday}
                  onChange={(event) =>
                    update({ weekday: Number(event.target.value) })
                  }
                  aria-label={t("scheduled.weekday")}
                >
                  {[1, 2, 3, 4, 5, 6, 0].map((day) => (
                    <option key={day} value={day}>
                      {weekdayName(day, i18n.language)}
                    </option>
                  ))}
                </select>
              )}
              {spec.frequency === "monthly" && (
                <label className="flex items-center gap-2 text-sm">
                  {t("scheduled.onDay")}
                  <input
                    type="number"
                    min={1}
                    max={28}
                    value={spec.monthDay}
                    onChange={(event) =>
                      update({ monthDay: Number(event.target.value) })
                    }
                    className={cn(fieldClass, "w-20")}
                  />
                </label>
              )}
              {["daily", "weekdays", "weekly", "monthly"].includes(
                spec.frequency,
              ) && (
                <input
                  type="time"
                  value={spec.time}
                  onChange={(event) => update({ time: event.target.value })}
                  aria-label={t("scheduled.time")}
                  className={cn(fieldClass, "w-32")}
                  data-testid="schedule-dialog-time"
                />
              )}
              {spec.frequency === "custom" && (
                <input
                  value={spec.cron}
                  onChange={(event) => update({ cron: event.target.value })}
                  placeholder="*/30 * * * *"
                  aria-label={t("scheduled.cron")}
                  className={cn(fieldClass, "font-mono")}
                  data-testid="schedule-dialog-cron"
                />
              )}
            </div>

            <select
              className={fieldClass}
              value={timezone}
              onChange={(event) => setTimezone(event.target.value)}
              aria-label={t("scheduled.timezone")}
              data-testid="schedule-dialog-timezone"
            >
              {zones.map((zone) => (
                <option key={zone} value={zone}>
                  {zone}
                </option>
              ))}
            </select>
            <p className="text-xs text-muted-foreground">
              {describeCron(cron, t, i18n.language)} · {timezone}
              <span className="ml-2 font-mono opacity-70">{cron}</span>
            </p>
          </fieldset>

          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-medium text-muted-foreground">
              {t("scheduled.message")}
            </span>
            <textarea
              className={cn(fieldClass, "min-h-[88px] resize-y")}
              value={message}
              maxLength={10000}
              onChange={(event) => setMessage(event.target.value)}
              placeholder={t("scheduled.messagePlaceholder")}
              data-testid="schedule-dialog-message"
            />
          </label>

          <label className="flex items-center justify-between gap-3">
            <span className="text-sm">{t("scheduled.active")}</span>
            <Switch checked={enabled} onCheckedChange={setEnabled} />
          </label>
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            {t("agents.cancel")}
          </Button>
          <Button
            onClick={handleSave}
            disabled={!flowId || !cron}
            loading={creating || updating}
            data-testid="schedule-dialog-save"
          >
            {t("agents.save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
