import { Panel } from "@xyflow/react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import { useGetFlowRunsQuery } from "@/controllers/API/queries/run-inspection";
import { ENABLE_INSPECTION_PANEL } from "@/customization/feature-flags";
import {
  pinnedRunId,
  useRunInspectionStore,
} from "@/stores/runInspectionStore";
import { useUtilityStore } from "@/stores/utilityStore";
import { formatRunTime } from "./run-data-utils";

/**
 * Keeps a pinned run visible on the canvas after the inspection panel closes,
 * with a way back to following the latest run.
 */
export default function PinnedRunChip() {
  const { t, i18n } = useTranslation();
  const flowId = useRunInspectionStore((state) => state.flowId);
  const runId = useRunInspectionStore((state) => pinnedRunId(state.selection));
  const followLatest = useRunInspectionStore((state) => state.followLatest);
  const nativeTracingEnabled = useUtilityStore(
    (state) => state.nativeTracingEnabled,
  );
  const { runs } = useGetFlowRunsQuery({
    flowId,
    enabled: nativeTracingEnabled && runId !== null,
  });

  // Without the inspection panel there is nowhere to show the pinned run.
  if (!ENABLE_INSPECTION_PANEL || !runId) return null;

  const time = formatRunTime(
    runs.find((run) => run.run_id === runId)?.started_at,
    i18n.language || undefined,
  );
  const label = time
    ? t("inspectionPanel.runData.pinnedChip", { time })
    : t("inspectionPanel.runData.pinnedChipNoTime", { id: runId.slice(0, 8) });

  return (
    <Panel position="top-center" className="!m-2">
      <div
        className="flex items-center gap-2 rounded-full border bg-background py-1 pl-3 pr-1 text-xs shadow"
        data-testid="pinned-run-chip"
      >
        <ForwardedIconComponent name="Pin" className="h-3.5 w-3.5" />
        <span>{label}</span>
        <Button
          variant="ghost"
          size="xs"
          className="h-6 rounded-full px-2 text-xs"
          onClick={followLatest}
          title={t("inspectionPanel.runData.clearPinnedLabel")}
          data-testid="pinned-run-chip-clear"
          ignoreTitleCase
        >
          {t("inspectionPanel.runData.clearPinned")}
        </Button>
      </div>
    </Panel>
  );
}
