import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import {
  ChipTabs,
  HeaderCreateButton,
  HeaderSearch,
  PAGE_CONTAINER,
  ShellHeader,
} from "@/components/core/shellHeader";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  type Schedule,
  type ScheduleRun,
  useDeleteSchedule,
  useGetScheduleRuns,
  useGetSchedules,
  useRunScheduleNow,
  useUpdateSchedule,
} from "@/controllers/API/queries/schedules";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useDocumentTitle } from "@/hooks/use-document-title";
import DeleteConfirmationModal from "@/modals/deleteConfirmationModal";
import AgentAvatar from "@/pages/AgentsPage/components/agent-avatar";
import useAlertStore from "@/stores/alertStore";
import { cn } from "@/utils/utils";
import ScheduleDialog from "./components/schedule-dialog";
import { describeCron, relativeTime } from "./helpers/cron";

const RUN_TONE: Record<string, string> = {
  completed: "bg-status-green",
  dispatched: "bg-status-blue animate-pulse",
  claimed: "bg-status-blue animate-pulse",
  pending: "bg-status-yellow",
  failed: "bg-status-red",
  dead: "bg-status-red",
};

function RunStatus({ run }: { run: ScheduleRun }) {
  const { t, i18n } = useTranslation();
  return (
    <span className="flex items-center gap-1.5">
      <span
        className={cn(
          "h-2 w-2 shrink-0 rounded-full",
          RUN_TONE[run.state] ?? "bg-muted-foreground",
        )}
      />
      {t(`scheduled.run.${run.state}`, { defaultValue: run.state })}
      <span className="text-muted-foreground">
        · {relativeTime(run.created_at, i18n.language)}
      </span>
      {run.manual && (
        <span className="rounded bg-muted px-1.5 text-[10px] uppercase tracking-wide text-muted-foreground">
          {t("scheduled.manual")}
        </span>
      )}
    </span>
  );
}

function RunHistory({ schedule }: { schedule: Schedule }) {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const { data: runs = [], isLoading } = useGetScheduleRuns(schedule.id);

  if (isLoading) return <Skeleton className="h-16 w-full rounded-lg" />;
  if (runs.length === 0) {
    return (
      <p className="text-xs text-muted-foreground">{t("scheduled.noRuns")}</p>
    );
  }
  return (
    <ul className="flex flex-col divide-y rounded-lg border">
      {runs.map((run) => (
        <li
          key={run.id}
          className="flex items-center justify-between gap-3 px-3 py-2 text-xs"
        >
          <div className="min-w-0">
            <RunStatus run={run} />
            {run.error && (
              <p className="mt-0.5 truncate text-destructive" title={run.error}>
                {run.error}
              </p>
            )}
          </div>
          {run.session_id && (
            <Button
              variant="ghost"
              size="xs"
              onClick={() =>
                navigate(`/agents/${schedule.flow_id}`, {
                  state: { sessionId: run.session_id },
                })
              }
            >
              {t("scheduled.openConversation")}
            </Button>
          )}
        </li>
      ))}
    </ul>
  );
}

function ScheduleRow({
  schedule,
  onEdit,
  onDelete,
}: {
  schedule: Schedule;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const { t, i18n } = useTranslation();
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const [expanded, setExpanded] = useState(false);
  const { mutate: updateSchedule } = useUpdateSchedule();
  const { mutate: runNow, isPending: running } = useRunScheduleNow();
  const title = schedule.agent_name || schedule.flow_name;
  // Overdue means the scheduler's next tick will fire it: say "due now".
  const nextDue =
    !!schedule.next_fire_at && Date.parse(schedule.next_fire_at) <= Date.now();
  const next = nextDue
    ? t("scheduled.dueNow")
    : relativeTime(schedule.next_fire_at, i18n.language);

  return (
    <li
      className="rounded-2xl border bg-background"
      data-testid={`schedule-row-${schedule.id}`}
    >
      <div className="flex items-center gap-4 p-4">
        <AgentAvatar
          seed={schedule.flow_id}
          picture={schedule.agent_picture}
          size={44}
        />
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          className="flex min-w-0 flex-1 flex-col items-start gap-0.5 text-left"
          aria-expanded={expanded}
        >
          <span className="flex items-center gap-2">
            <span className="truncate font-medium">{title}</span>
            {!schedule.enabled && (
              <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-muted-foreground">
                {t("scheduled.paused")}
              </span>
            )}
          </span>
          <span className="text-sm text-muted-foreground">
            {describeCron(schedule.cron, t, i18n.language)} ·{" "}
            {schedule.timezone}
          </span>
          {schedule.input_value && (
            <span className="line-clamp-1 text-sm italic text-muted-foreground">
              “{schedule.input_value}”
            </span>
          )}
        </button>
        <div className="hidden w-48 shrink-0 flex-col items-end gap-1 text-xs md:flex">
          {schedule.enabled && next && (
            <span className="text-muted-foreground">
              {t("scheduled.nextRun", { when: next })}
            </span>
          )}
          {schedule.last_run && <RunStatus run={schedule.last_run} />}
          {schedule.last_error && (
            <span
              className="max-w-full truncate text-destructive"
              title={schedule.last_error}
            >
              {schedule.last_error}
            </span>
          )}
        </div>
        <Switch
          checked={schedule.enabled}
          onCheckedChange={(enabled) =>
            updateSchedule({ id: schedule.id, changes: { enabled } })
          }
          aria-label={t("scheduled.active")}
          data-testid={`schedule-toggle-${schedule.id}`}
        />
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="iconMd"
              aria-label={t("scheduled.options")}
              data-testid={`schedule-menu-${schedule.id}`}
            >
              <ForwardedIconComponent name="Ellipsis" className="h-4 w-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-44">
            <DropdownMenuItem
              disabled={running}
              onSelect={() =>
                runNow(schedule.id, {
                  onSuccess: () => {
                    setExpanded(true);
                    setSuccessData({ title: t("scheduled.runQueued") });
                  },
                  onError: () =>
                    setErrorData({ title: t("scheduled.runError") }),
                })
              }
            >
              <ForwardedIconComponent name="Play" className="mr-2 h-4 w-4" />
              {t("scheduled.runNow")}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={onEdit}>
              <ForwardedIconComponent
                name="SquarePen"
                className="mr-2 h-4 w-4"
              />
              {t("shell.edit")}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              onSelect={onDelete}
              className="text-destructive focus:text-destructive"
            >
              <ForwardedIconComponent name="Trash2" className="mr-2 h-4 w-4" />
              {t("shell.delete")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {expanded && (
        <div className="border-t px-4 py-3">
          <p className="mb-2 text-xs font-medium text-muted-foreground">
            {t("scheduled.recentRuns")}
          </p>
          <RunHistory schedule={schedule} />
        </div>
      )}
    </li>
  );
}

/** /scheduled — flows and agents that run on their own, on a cron. */
export default function ScheduledPage() {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useCustomNavigate();
  const { data: allSchedules = [], isLoading } = useGetSchedules();
  const [tab, setTab] = useState<"all" | "active" | "paused">("all");
  const [search, setSearch] = useState("");
  const query = search.trim().toLowerCase();
  const schedules = allSchedules.filter(
    (schedule) =>
      (tab === "all" || (tab === "active") === schedule.enabled) &&
      (!query ||
        [
          schedule.agent_name,
          schedule.flow_name,
          schedule.name,
          schedule.input_value,
        ]
          .filter(Boolean)
          .some((text) => text!.toLowerCase().includes(query))),
  );
  const { mutate: deleteSchedule } = useDeleteSchedule();
  const [dialog, setDialog] = useState<{
    schedule?: Schedule;
    flowId?: string;
  } | null>(null);
  const [toDelete, setToDelete] = useState<Schedule | null>(null);

  useDocumentTitle(t("shell.scheduled"));

  // "Schedule" from an agent card lands here with that flow preselected.
  useEffect(() => {
    const flowId = (location.state as { newForFlow?: string } | null)
      ?.newForFlow;
    if (flowId) {
      setDialog({ flowId });
      navigate(location.pathname, { replace: true, state: null });
    }
  }, [location.state, location.pathname, navigate]);

  return (
    <div
      className="flex h-full w-full flex-col overflow-y-auto"
      data-testid="scheduled-page"
    >
      <div className={PAGE_CONTAINER}>
        <ShellHeader
          left={
            <ChipTabs
              value={tab}
              onChange={setTab}
              tabs={[
                { value: "all", label: t("scheduled.tabAll") },
                { value: "active", label: t("scheduled.tabActive") },
                { value: "paused", label: t("scheduled.tabPaused") },
              ]}
            />
          }
          right={
            <>
              <HeaderSearch
                value={search}
                onChange={setSearch}
                placeholder={t("scheduled.search")}
                testId="scheduled-search"
              />
              <HeaderCreateButton
                label={t("scheduled.newSchedule")}
                onClick={() => setDialog({})}
                testId="scheduled-new"
              />
            </>
          }
        />
        <div className="sr-only">
          <h1>{t("shell.scheduled")}</h1>
          <p>{t("scheduled.subtitle")}</p>
        </div>

        {isLoading ? (
          <div className="flex flex-col gap-3">
            {Array.from({ length: 3 }).map((_, i) => (
              <Skeleton key={i} className="h-20 rounded-2xl" />
            ))}
          </div>
        ) : schedules.length === 0 && allSchedules.length > 0 ? (
          <p className="py-16 text-center text-sm text-muted-foreground">
            {t("scheduled.noResults")}
          </p>
        ) : schedules.length === 0 ? (
          <div className="flex flex-col items-center gap-4 rounded-2xl border border-dashed py-16 text-center">
            <AgentAvatar
              seed="nothing-scheduled"
              picture="People/People Avatar-02-12.svg"
              size={72}
            />
            <div className="flex max-w-md flex-col gap-1">
              <h2 className="font-semibold">{t("scheduled.emptyTitle")}</h2>
              <p className="text-sm text-muted-foreground">
                {t("scheduled.emptyBody")}
              </p>
            </div>
            <Button onClick={() => setDialog({})}>
              {t("scheduled.newSchedule")}
            </Button>
          </div>
        ) : (
          <ul className="flex flex-col gap-3">
            {schedules.map((schedule) => (
              <ScheduleRow
                key={schedule.id}
                schedule={schedule}
                onEdit={() => setDialog({ schedule })}
                onDelete={() => setToDelete(schedule)}
              />
            ))}
          </ul>
        )}
      </div>

      <ScheduleDialog
        open={!!dialog}
        onOpenChange={(open) => !open && setDialog(null)}
        schedule={dialog?.schedule}
        initialFlowId={dialog?.flowId}
      />
      {toDelete && (
        <DeleteConfirmationModal
          open={!!toDelete}
          setOpen={(open) => !open && setToDelete(null)}
          onConfirm={() => {
            deleteSchedule(toDelete.id);
            setToDelete(null);
          }}
          description={t("scheduled.deleteDescription")}
        >
          <></>
        </DeleteConfirmationModal>
      )}
    </div>
  );
}
