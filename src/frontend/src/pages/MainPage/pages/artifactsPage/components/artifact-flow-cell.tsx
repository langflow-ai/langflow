import { useTranslation } from "react-i18next";
import { Skeleton } from "@/components/ui/skeleton";
import { CustomLink } from "@/customization/components/custom-link";
import type { ArtifactFlowCell as ArtifactFlowCellState } from "../artifacts-page.types";

/**
 * The Flow column. A resolved flow is a link; a flow that is gone, or an id no
 * flow answers to, reads the same way — "Flow unavailable", plain text, no
 * link to nowhere. The dangling id goes in the tooltip so support can see it
 * without it taking column width.
 */
export const ArtifactFlowCell = ({ flow }: { flow: ArtifactFlowCellState }) => {
  const { t } = useTranslation();

  if (flow.state === "pending") {
    return (
      <Skeleton className="h-4 w-24" data-testid="artifact-flow-pending" />
    );
  }

  if (flow.state === "resolved") {
    return (
      <CustomLink
        to={`/flow/${flow.flowId}`}
        className="block min-w-0 truncate text-sm font-medium text-primary hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        title={flow.name}
        data-testid="artifact-flow-link"
      >
        {flow.name}
      </CustomLink>
    );
  }

  return (
    <span
      className="block min-w-0 truncate text-sm text-muted-foreground"
      title={
        flow.state === "unresolved"
          ? t("artifacts.flowUnavailableId", { flowId: flow.flowId })
          : undefined
      }
      data-testid="artifact-flow-unavailable"
    >
      {t("artifacts.flowUnavailable")}
    </span>
  );
};
