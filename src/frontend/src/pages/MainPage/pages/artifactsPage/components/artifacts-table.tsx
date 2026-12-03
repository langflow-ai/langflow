import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import {
  PLAYGROUND_ARTIFACT_CARD_ATTR,
  PLAYGROUND_ARTIFACT_KIND_ICONS,
} from "@/components/core/chatComponents/artifact/playground-artifact.constants";
import type { PlaygroundArtifactInfo } from "@/components/core/chatComponents/artifact/playground-artifact.types";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatRelativeTime } from "@/utils/dateTime";
import type { ArtifactRow } from "../artifacts-page.types";
import { ArtifactFlowCell } from "./artifact-flow-cell";

interface ArtifactsTableProps {
  rows: ArtifactRow[];
  onOpen: (artifact: PlaygroundArtifactInfo) => void;
  onRename: (artifact: PlaygroundArtifactInfo) => void;
  onDelete: (artifact: PlaygroundArtifactInfo) => void;
}

/**
 * The gallery table. Every text cell truncates with the full value in its
 * tooltip and sits in a `min-w-0` box, so a 300-character title with no spaces
 * cannot push a column — or the page — wider than its container. The whole
 * table scrolls horizontally below its `min-w`, which keeps it readable at
 * 768px instead of collapsing the columns into each other.
 */
export const ArtifactsTable = ({
  rows,
  onOpen,
  onRename,
  onDelete,
}: ArtifactsTableProps) => {
  const { t } = useTranslation();

  return (
    <div className="overflow-x-auto" data-testid="artifacts-table-scroll">
      <Table className="min-w-[48rem] table-fixed">
        <TableHeader>
          <TableRow>
            <TableHead className="w-[38%]">
              {t("artifacts.columnTitle")}
            </TableHead>
            <TableHead className="w-[14%]">
              {t("artifacts.columnKind")}
            </TableHead>
            <TableHead className="w-[22%]">
              {t("artifacts.columnFlow")}
            </TableHead>
            <TableHead className="w-[10%]">
              {t("artifacts.columnVersions")}
            </TableHead>
            <TableHead className="w-[12%]">
              {t("artifacts.columnUpdated")}
            </TableHead>
            <TableHead className="w-[4%]">
              <span className="sr-only">{t("artifacts.columnActions")}</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(({ artifact, flow }) => (
            <TableRow
              key={artifact.id}
              data-testid={`artifact-row-${artifact.id}`}
            >
              <TableCell>
                <button
                  type="button"
                  {...{ [PLAYGROUND_ARTIFACT_CARD_ATTR]: artifact.id }}
                  onClick={() => onOpen(artifact)}
                  aria-label={t("playgroundArtifact.openCard", {
                    title: artifact.title,
                  })}
                  data-testid={`artifact-open-${artifact.id}`}
                  className="flex w-full min-w-0 items-center gap-3 text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <ForwardedIconComponent
                    name={PLAYGROUND_ARTIFACT_KIND_ICONS[artifact.kind]}
                    className="h-4 w-4 flex-shrink-0 text-muted-foreground"
                    aria-hidden
                  />
                  <span
                    className="min-w-0 truncate text-sm font-medium"
                    title={artifact.title}
                  >
                    {artifact.title}
                  </span>
                </button>
              </TableCell>
              <TableCell className="text-sm text-muted-foreground">
                {t(`playgroundArtifact.kind.${artifact.kind}`)}
              </TableCell>
              <TableCell>
                <ArtifactFlowCell flow={flow} />
              </TableCell>
              <TableCell className="text-sm text-muted-foreground">
                {artifact.latest_version}
              </TableCell>
              <TableCell className="whitespace-nowrap text-sm text-muted-foreground">
                {formatRelativeTime(artifact.updated_at)}
              </TableCell>
              <TableCell>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button
                      variant="ghost"
                      size="icon"
                      className="h-8 w-8"
                      data-testid={`artifact-actions-${artifact.id}`}
                      aria-label={t("artifacts.actionsMenu", {
                        title: artifact.title,
                      })}
                    >
                      <ForwardedIconComponent
                        name="EllipsisVertical"
                        className="h-4 w-4"
                      />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem
                      onClick={() => onRename(artifact)}
                      data-testid={`artifact-rename-${artifact.id}`}
                    >
                      <ForwardedIconComponent
                        name="Pencil"
                        className="mr-2 h-4 w-4"
                      />
                      {t("artifacts.rename")}
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      className="text-destructive focus:text-destructive"
                      onClick={() => onDelete(artifact)}
                      data-testid={`artifact-delete-${artifact.id}`}
                    >
                      <ForwardedIconComponent
                        name="Trash2"
                        className="mr-2 h-4 w-4"
                      />
                      {t("artifacts.delete")}
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
};
