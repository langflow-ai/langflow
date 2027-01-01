import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type {
  RunStatus,
  RunSummary,
} from "@/controllers/API/queries/run-inspection";
import { formatTotalLatency } from "@/pages/FlowPage/components/TraceComponent/traceViewHelpers";
import type { RunSelection } from "@/stores/runInspectionStore";
import { cn } from "@/utils/utils";
import { keepSelectionOnEscape } from "./keep-selection-on-escape";
import { formatRunTime } from "./run-data-utils";

const LATEST_VALUE = "latest";

const STATUS_ICON: Record<RunStatus, { name: string; className: string }> = {
  ok: { name: "CircleCheck", className: "text-status-green" },
  error: { name: "CircleX", className: "text-status-red" },
  unset: { name: "CircleDashed", className: "text-muted-foreground" },
};

export function RunStatusIcon({ status }: { status: RunStatus }) {
  const { t } = useTranslation();
  const icon = STATUS_ICON[status] ?? STATUS_ICON.unset;
  return (
    <span className="inline-flex items-center">
      <ForwardedIconComponent
        name={icon.name}
        className={cn("h-3.5 w-3.5 shrink-0", icon.className)}
      />
      <span className="sr-only">
        {t(`inspectionPanel.runData.status.${status}`)}
      </span>
    </span>
  );
}

interface RunSelectorProps {
  selection: RunSelection;
  /** The run shown now: the pinned run, or the run "Latest run" resolves to. */
  selectedRunId: string | null;
  /** Start time of the shown run when it is not in the loaded pages. */
  selectedRunStartedAt?: string | null;
  runs: RunSummary[];
  isLoading: boolean;
  hasMore: boolean;
  isLoadingMore: boolean;
  onLoadMore: () => void;
  onOpen: () => void;
  onFollowLatest: () => void;
  onPin: (runId: string) => void;
}

/**
 * Picks the run the inspector shows: "Latest run", which follows the newest
 * run, or one recorded run, which stays pinned until the builder clears it.
 */
export default function RunSelector({
  selection,
  selectedRunId,
  selectedRunStartedAt,
  runs,
  isLoading,
  hasMore,
  isLoadingMore,
  onLoadMore,
  onOpen,
  onFollowLatest,
  onPin,
}: RunSelectorProps) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language || undefined;
  const selectedRun = runs.find((run) => run.run_id === selectedRunId);
  const selectedTime = formatRunTime(
    selectedRun?.started_at ?? selectedRunStartedAt,
    locale,
  );

  const triggerLabel =
    selection.mode === "latest"
      ? selectedTime
        ? `${t("inspectionPanel.runData.latestRun")} · ${selectedTime}`
        : t("inspectionPanel.runData.latestRun")
      : selectedTime
        ? t("inspectionPanel.runData.runFrom", { time: selectedTime })
        : t("inspectionPanel.runData.runId", {
            id: selection.runId.slice(0, 8),
          });

  return (
    <DropdownMenu onOpenChange={(open) => open && onOpen()}>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="xs"
          className="h-8 w-full justify-between gap-2 px-2 text-xs"
          aria-label={`${t("inspectionPanel.runData.selectRun")}: ${triggerLabel}`}
          data-testid="run-data-run-selector"
        >
          <span className="flex min-w-0 items-center gap-1.5">
            <ForwardedIconComponent
              name={selection.mode === "pinned" ? "Pin" : "History"}
              className="h-3.5 w-3.5 shrink-0"
            />
            <span className="truncate">{triggerLabel}</span>
          </span>
          <ForwardedIconComponent
            name="ChevronDown"
            className="h-3.5 w-3.5 shrink-0"
          />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        className="max-h-80 w-[288px] overflow-y-auto"
        onEscapeKeyDown={keepSelectionOnEscape}
        data-testid="run-data-run-menu"
      >
        <DropdownMenuRadioGroup
          value={selection.mode === "latest" ? LATEST_VALUE : selection.runId}
          onValueChange={(value) =>
            value === LATEST_VALUE ? onFollowLatest() : onPin(value)
          }
        >
          <DropdownMenuRadioItem
            value={LATEST_VALUE}
            className="flex flex-col items-start gap-0.5"
            data-testid="run-data-run-option-latest"
          >
            <span className="text-sm">
              {t("inspectionPanel.runData.latestRun")}
            </span>
            <span className="text-xs text-muted-foreground">
              {t("inspectionPanel.runData.latestRunHint")}
            </span>
          </DropdownMenuRadioItem>
          <DropdownMenuSeparator />
          <DropdownMenuLabel className="text-xs text-muted-foreground">
            {t("inspectionPanel.runData.recentRuns")}
          </DropdownMenuLabel>
          {runs.map((run) => {
            const time =
              formatRunTime(run.started_at, locale) ??
              t("inspectionPanel.runData.runId", {
                id: run.run_id.slice(0, 8),
              });
            return (
              <DropdownMenuRadioItem
                key={run.run_id}
                value={run.run_id}
                className="flex items-center gap-2 text-xs"
                data-testid={`run-data-run-option-${run.run_id}`}
              >
                <RunStatusIcon status={run.status} />
                <span className="flex-1 truncate">{time}</span>
                {run.trigger_event_id && (
                  <span className="inline-flex items-center">
                    <ForwardedIconComponent
                      name="Zap"
                      className="h-3.5 w-3.5 text-muted-foreground"
                    />
                    <span className="sr-only">
                      {t("inspectionPanel.runData.triggerRun")}
                    </span>
                  </span>
                )}
                <span className="text-muted-foreground">
                  {formatTotalLatency(run.latency_ms)}
                </span>
              </DropdownMenuRadioItem>
            );
          })}
        </DropdownMenuRadioGroup>
        {isLoading && (
          <DropdownMenuItem disabled className="text-xs">
            {t("inspectionPanel.runData.loadingRuns")}
          </DropdownMenuItem>
        )}
        {!isLoading && runs.length === 0 && (
          <DropdownMenuItem disabled className="text-xs">
            {t("inspectionPanel.runData.noRunsListed")}
          </DropdownMenuItem>
        )}
        {hasMore && (
          <DropdownMenuItem
            className="text-xs"
            disabled={isLoadingMore}
            onSelect={(event) => {
              // Keep the menu open so the older runs appear in place.
              event.preventDefault();
              onLoadMore();
            }}
            data-testid="run-data-load-older-runs"
          >
            {t("inspectionPanel.runData.loadOlderRuns")}
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
