import axios from "axios";
import { type ReactNode, useEffect, useReducer, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  type ComponentRunRecord,
  useGetComponentRunRecordQuery,
  useGetFlowRunsQuery,
} from "@/controllers/API/queries/run-inspection";
import { formatTotalLatency } from "@/pages/FlowPage/components/TraceComponent/traceViewHelpers";
import useFlowStore from "@/stores/flowStore";
import {
  resolveSelectedRunId,
  useRunInspectionStore,
} from "@/stores/runInspectionStore";
import { useUtilityStore } from "@/stores/utilityStore";
import type { NodeDataType } from "@/types/flow";
import { parseApiTimestamp } from "@/utils/dateTime";
import { keepSelectionOnEscape } from "./keep-selection-on-escape";
import RunDataSections from "./RunDataSections";
import RunSelector, { RunStatusIcon } from "./RunSelector";
import {
  formatRunTime,
  RECORD_RETRY_WINDOW_MS,
  recordRefetchInterval,
  shortComponentId,
} from "./run-data-utils";

interface RunDataTabProps {
  data: NodeDataType;
}

function StateMessage({
  icon,
  title,
  description,
  testId,
  spin = false,
  action,
  children,
}: {
  icon: string;
  title: string;
  description?: string;
  testId: string;
  spin?: boolean;
  action?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div
      className="flex flex-col items-center gap-2 px-2 py-8 text-center text-sm text-muted-foreground"
      data-testid={testId}
      role="status"
    >
      <ForwardedIconComponent
        name={icon}
        className={spin ? "h-5 w-5 animate-spin" : "h-5 w-5"}
      />
      <p className="font-medium text-foreground">{title}</p>
      {description && <p className="text-xs">{description}</p>}
      {children}
      {action}
    </div>
  );
}

function isNotFound(error: unknown): boolean {
  return axios.isAxiosError(error) && error.response?.status === 404;
}

/**
 * The **Run data** tab: what the selected component received and returned in
 * the selected run. The run stays selected when the builder moves between
 * components, and the component stays selected when the builder changes runs.
 */
export default function RunDataTab({ data }: RunDataTabProps) {
  const { t, i18n } = useTranslation();
  const locale = i18n.language || undefined;
  const componentId = data.id;
  const displayName = data.node?.display_name ?? componentId;

  const nativeTracingEnabled = useUtilityStore(
    (state) => state.nativeTracingEnabled,
  );
  const flowId = useRunInspectionStore((state) => state.flowId);
  const selection = useRunInspectionStore((state) => state.selection);
  const liveRun = useRunInspectionStore((state) => state.liveRun);
  const execution = useRunInspectionStore(
    (state) => state.executionByComponent[componentId] ?? 1,
  );
  const setExecution = useRunInspectionStore((state) => state.setExecution);
  const pinRun = useRunInspectionStore((state) => state.pinRun);
  const followLatest = useRunInspectionStore((state) => state.followLatest);
  const flowUpdatedAt = useFlowStore((state) => state.currentFlow?.updated_at);
  const [expanded, setExpanded] = useState(false);
  const [, rerender] = useReducer((count: number) => count + 1, 0);

  const runsQuery = useGetFlowRunsQuery({
    flowId,
    enabled: nativeTracingEnabled,
  });
  const runId = resolveSelectedRunId(
    { selection, liveRun },
    runsQuery.runs[0]?.run_id,
  );
  const isLiveRun = liveRun !== null && runId === liveRun.runId;
  const inProgress = isLiveRun && liveRun.settledAt === null;
  // The record of a run the canvas just finished is written a moment later.
  const retryUntil =
    isLiveRun && liveRun.settledAt !== null
      ? liveRun.settledAt + RECORD_RETRY_WINDOW_MS
      : null;

  const recordQuery = useGetComponentRunRecordQuery(
    { flowId, runId, componentId, execution },
    {
      enabled: nativeTracingEnabled && !inProgress,
      refetchInterval: (query) =>
        recordRefetchInterval(
          query.state.data as ComponentRunRecord | undefined,
          query.state.dataUpdateCount,
          retryUntil,
        ),
    },
  );
  const record = recordQuery.data as ComponentRunRecord | undefined;
  const executionCount =
    record?.state === "recorded" ? record.execution_count : 0;
  const shownExecution =
    record?.state === "recorded"
      ? record.executions.find((item) => item.execution === execution)
      : undefined;

  // Polling stops when the retry window closes; render once more then so the
  // message moves from "Run in progress" to "not available yet".
  useEffect(() => {
    if (retryUntil === null) return;
    const delay = retryUntil - Date.now();
    if (delay <= 0) return;
    const timer = setTimeout(rerender, delay);
    return () => clearTimeout(timer);
  }, [retryUntil]);

  // A build number from another run, or from before a loop shrank, may not exist here.
  useEffect(() => {
    if (executionCount > 0 && execution > executionCount) {
      setExecution(componentId, executionCount);
    }
  }, [componentId, execution, executionCount, setExecution]);

  const header = (
    <div className="flex flex-col gap-0.5" data-testid="run-data-component">
      <span className="truncate text-sm font-medium text-foreground">
        {displayName}
      </span>
      <span
        className="truncate font-mono text-[11px] text-muted-foreground"
        title={componentId}
      >
        <span className="sr-only">
          {t("inspectionPanel.runData.componentIdLabel")}:{" "}
        </span>
        {shortComponentId(componentId)}
      </span>
    </div>
  );

  if (!nativeTracingEnabled) {
    return (
      <div className="flex flex-col gap-3 p-4" data-testid="run-data-tab">
        {header}
        <StateMessage
          icon="CircleOff"
          title={t("inspectionPanel.runData.tracingOff")}
          testId="run-data-tracing-off"
        />
      </div>
    );
  }

  const retryButton = (onRetry: () => void) => (
    <Button
      variant="outline"
      size="xs"
      onClick={onRetry}
      data-testid="run-data-retry"
      ignoreTitleCase
    >
      {t("inspectionPanel.runData.retry")}
    </Button>
  );

  let body: ReactNode;
  if (!runId) {
    if (runsQuery.isLoading) {
      body = (
        <StateMessage
          icon="Loader2"
          spin
          title={t("inspectionPanel.runData.loading")}
          testId="run-data-loading"
        />
      );
    } else if (runsQuery.isError) {
      body = (
        <StateMessage
          icon="TriangleAlert"
          title={t("inspectionPanel.runData.loadError")}
          testId="run-data-load-error"
          action={retryButton(() => void runsQuery.refetch())}
        />
      );
    } else {
      body = (
        <StateMessage
          icon="Play"
          title={t("inspectionPanel.runData.noRuns")}
          testId="run-data-no-runs"
        />
      );
    }
  } else if (inProgress) {
    body = (
      <StateMessage
        icon="Loader2"
        spin
        title={t("inspectionPanel.runData.inProgress")}
        description={t("inspectionPanel.runData.inProgressHint")}
        testId="run-data-in-progress"
      />
    );
  } else if (recordQuery.isError) {
    body = isNotFound(recordQuery.error) ? (
      <StateMessage
        icon="SearchX"
        title={t("inspectionPanel.runData.runNotInFlow")}
        testId="run-data-run-not-in-flow"
      />
    ) : (
      <StateMessage
        icon="TriangleAlert"
        title={t("inspectionPanel.runData.loadError")}
        testId="run-data-load-error"
        action={retryButton(() => void recordQuery.refetch())}
      />
    );
  } else if (!record) {
    body = (
      <StateMessage
        icon="Loader2"
        spin
        title={t("inspectionPanel.runData.loading")}
        testId="run-data-loading"
      />
    );
  } else if (record.state === "run_not_found") {
    body =
      retryUntil !== null && Date.now() < retryUntil ? (
        <StateMessage
          icon="Loader2"
          spin
          title={t("inspectionPanel.runData.inProgress")}
          description={t("inspectionPanel.runData.inProgressHint")}
          testId="run-data-in-progress"
        />
      ) : (
        <StateMessage
          icon="Clock"
          title={t("inspectionPanel.runData.runUnavailable")}
          description={t("inspectionPanel.runData.runUnavailableHint")}
          testId="run-data-run-unavailable"
          action={retryButton(() => void recordQuery.refetch())}
        />
      );
  } else if (record.state === "not_executed") {
    const runStart = parseApiTimestamp(record.run?.started_at);
    const flowUpdated = parseApiTimestamp(flowUpdatedAt);
    const mayBeNewer =
      runStart !== null && flowUpdated !== null && flowUpdated > runStart;
    body = (
      <StateMessage
        icon="CircleSlash"
        title={t("inspectionPanel.runData.notExecuted")}
        testId="run-data-not-executed"
      >
        <div className="flex flex-col gap-1 text-left text-xs">
          <span>{t("inspectionPanel.runData.notExecutedCauses")}</span>
          <ul className="list-disc pl-4">
            <li>{t("inspectionPanel.runData.causeBranch")}</li>
            <li>{t("inspectionPanel.runData.causeFrozen")}</li>
            <li>{t("inspectionPanel.runData.causePartial")}</li>
          </ul>
          {mayBeNewer && (
            <span data-testid="run-data-may-be-newer">
              {t("inspectionPanel.runData.mayBeNewer")}
            </span>
          )}
        </div>
      </StateMessage>
    );
  } else if (!shownExecution) {
    body = (
      <StateMessage
        icon="Loader2"
        spin
        title={t("inspectionPanel.runData.loading")}
        testId="run-data-loading"
      />
    );
  } else {
    const executionLabel = t("inspectionPanel.runData.execution", {
      current: shownExecution.execution,
      total: executionCount,
    });
    const runTime = formatRunTime(record.run?.started_at, locale);
    body = (
      <div className="flex flex-col gap-3" data-testid="run-data-record">
        {executionCount > 1 && (
          <div
            className="flex items-center justify-between gap-2 text-xs"
            data-testid="run-data-execution-selector"
          >
            <Button
              variant="ghost"
              size="iconSm"
              disabled={execution <= 1}
              onClick={() => setExecution(componentId, execution - 1)}
              aria-label={t("inspectionPanel.runData.previousExecution")}
              data-testid="run-data-previous-execution"
            >
              <ForwardedIconComponent name="ChevronLeft" className="h-4 w-4" />
            </Button>
            <span aria-live="polite">{executionLabel}</span>
            <Button
              variant="ghost"
              size="iconSm"
              disabled={execution >= executionCount}
              onClick={() => setExecution(componentId, execution + 1)}
              aria-label={t("inspectionPanel.runData.nextExecution")}
              data-testid="run-data-next-execution"
            >
              <ForwardedIconComponent name="ChevronRight" className="h-4 w-4" />
            </Button>
          </div>
        )}
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span className="flex items-center gap-1.5">
            <RunStatusIcon status={shownExecution.status} />
            <span>
              {t(`inspectionPanel.runData.status.${shownExecution.status}`)}
            </span>
            <span>· {formatTotalLatency(shownExecution.latency_ms)}</span>
          </span>
          <ShadTooltip content={t("inspectionPanel.runData.expandLabel")}>
            <Button
              variant="ghost"
              size="iconSm"
              onClick={() => setExpanded(true)}
              aria-label={t("inspectionPanel.runData.expandLabel")}
              data-testid="run-data-expand"
            >
              <ForwardedIconComponent name="Maximize2" className="h-4 w-4" />
            </Button>
          </ShadTooltip>
        </div>
        <RunDataSections execution={shownExecution} data={data} />
        <Dialog open={expanded} onOpenChange={setExpanded}>
          <DialogContent
            className="max-h-[85vh] max-w-4xl overflow-y-auto"
            onEscapeKeyDown={keepSelectionOnEscape}
            data-testid="run-data-dialog"
          >
            <DialogHeader>
              <DialogTitle>
                {t("inspectionPanel.runData.dialogTitle", {
                  name: displayName,
                })}
              </DialogTitle>
              <DialogDescription>
                {[
                  runTime &&
                    t("inspectionPanel.runData.runFrom", { time: runTime }),
                  executionCount > 1 && executionLabel,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </DialogDescription>
            </DialogHeader>
            <RunDataSections
              execution={shownExecution}
              data={data}
              defaultExpandDepth={2}
              testIdPrefix="run-data-dialog"
            />
          </DialogContent>
        </Dialog>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3 p-4" data-testid="run-data-tab">
      {header}
      <RunSelector
        selection={selection}
        selectedRunId={runId}
        selectedRunStartedAt={
          record?.run_id === runId ? record.run?.started_at : null
        }
        runs={runsQuery.runs}
        isLoading={runsQuery.isLoading}
        hasMore={runsQuery.hasNextPage}
        isLoadingMore={runsQuery.isFetchingNextPage}
        onLoadMore={() => void runsQuery.fetchNextPage()}
        onOpen={() => void runsQuery.refetch()}
        onFollowLatest={followLatest}
        onPin={pinRun}
      />
      {body}
    </div>
  );
}
