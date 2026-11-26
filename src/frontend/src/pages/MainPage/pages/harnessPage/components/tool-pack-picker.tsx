import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogTitle,
} from "@/components/ui/dialog";
import { useGetFoldersQuery } from "@/controllers/API/queries/folders/use-get-folders";
import {
  type ToolPackReference,
  useProjectToolPack,
} from "@/controllers/API/queries/folders/use-project-tool-pack";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import type { FlowType } from "@/types/flow";
import {
  appliedPackTools,
  dependencyChanges,
  exportChanges,
  packProjectPath,
  shortRevision,
} from "../tool-packs";
import { ProjectChoiceField } from "./project-choice-field";

type Props = {
  projectId: string;
  references?: string;
  value: ToolPackReference[];
  saved: ToolPackReference[];
  agent?: FlowType;
  disabled?: boolean;
  onChange: (references: ToolPackReference[]) => void;
};

export function ToolPackPicker({
  projectId,
  references = "",
  value,
  saved,
  agent,
  disabled,
  onChange,
}: Props) {
  const { t } = useTranslation();
  const folders = useGetFoldersQuery();
  const [reviewing, setReviewing] = useState<string>();
  const trigger = useRef<HTMLButtonElement>(null);
  const chooser = useRef<HTMLButtonElement>(null);
  const choices = (folders.data ?? []).filter(
    (project) =>
      project.project_type === references &&
      project.id !== projectId &&
      !value.some((reference) => reference.project_id === project.id),
  );
  const review = (id: string, button: HTMLButtonElement | null) => {
    trigger.current = button;
    setReviewing(id);
  };
  return (
    <div className="space-y-4" data-testid="tool-pack-picker">
      <p className="text-xs leading-relaxed text-muted-foreground">
        {t("toolPacks.description")}
      </p>
      <ul className="divide-y divide-border rounded-md border border-border empty:hidden">
        {value.map((reference) => (
          <PackRow
            key={reference.project_id}
            reference={reference}
            harnessId={projectId}
            name={
              folders.data?.find(
                (project) => project.id === reference.project_id,
              )?.name
            }
            pending={
              !saved.some(
                (item) =>
                  item.project_id === reference.project_id &&
                  item.revision === reference.revision,
              )
            }
            disabled={disabled}
            onReview={(button) => review(reference.project_id, button)}
            onRemove={() =>
              onChange(
                value.filter(
                  (item) => item.project_id !== reference.project_id,
                ),
              )
            }
          />
        ))}
      </ul>
      {folders.isError ? (
        <div role="alert" className="space-y-2 text-sm">
          <p>{t("toolPacks.listError")}</p>
          <Button
            ignoreTitleCase
            variant="outline"
            size="sm"
            onClick={() => void folders.refetch()}
          >
            {t("toolPacks.retry")}
          </Button>
        </div>
      ) : folders.isLoading ? (
        <p role="status" className="text-sm text-muted-foreground">
          {t("toolPacks.loading")}
        </p>
      ) : choices.length ? (
        // Picking opens the review: a pick that is not reviewed is not attached.
        <ProjectChoiceField
          name="tool-pack-picker"
          label={t("toolPacks.choose")}
          placeholder={t("toolPacks.choose")}
          className="h-10"
          value=""
          disabled={disabled || !agent}
          triggerRef={chooser}
          onChange={(id) => review(id, chooser.current)}
          options={Object.fromEntries(
            choices.map((project) => [project.id, project.name]),
          )}
        />
      ) : !value.length ? (
        <p className="text-sm text-muted-foreground">{t("toolPacks.empty")}</p>
      ) : null}
      <Dialog
        open={!!reviewing}
        onOpenChange={(open) => {
          if (!open) setReviewing(undefined);
        }}
      >
        <DialogContent
          className="flex max-h-[85vh] max-w-2xl flex-col overflow-hidden"
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            trigger.current?.focus();
          }}
        >
          <DialogTitle>{t("toolPacks.reviewTitle")}</DialogTitle>
          <DialogDescription>{t("toolPacks.reviewHelp")}</DialogDescription>
          {reviewing && (
            <PackReview
              key={reviewing}
              projectId={reviewing}
              harnessId={projectId}
              previous={saved.find((item) => item.project_id === reviewing)}
              agent={agent}
              disabled={disabled || !agent}
              onAccept={(reference) => {
                onChange(
                  value.some((item) => item.project_id === reference.project_id)
                    ? value.map((item) =>
                        item.project_id === reference.project_id
                          ? reference
                          : item,
                      )
                    : [...value, reference],
                );
                setReviewing(undefined);
              }}
            />
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

function PackRow({
  reference,
  name,
  harnessId,
  pending,
  disabled,
  onReview,
  onRemove,
}: {
  reference: ToolPackReference;
  name?: string;
  harnessId: string;
  pending: boolean;
  disabled?: boolean;
  onReview: (button: HTMLButtonElement) => void;
  onRemove: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const pack = useProjectToolPack({ projectId: reference.project_id });
  const changed = pack.data?.reference.revision !== reference.revision;
  const label = pack.data?.name ?? name ?? reference.project_id;
  return (
    <li className="space-y-2 p-3" aria-label={label}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <p className="break-words text-sm font-medium">{label}</p>
          <p
            className={`text-xs ${pack.isError || (pack.data && changed) ? "text-destructive" : "text-muted-foreground"}`}
          >
            {t(
              pack.isError
                ? "toolPacks.unavailable"
                : pack.isLoading
                  ? "toolPacks.loading"
                  : changed
                    ? "toolPacks.changed"
                    : pending
                      ? "toolPacks.pending"
                      : "toolPacks.current",
            )}
          </p>
        </div>
        <Button
          ignoreTitleCase
          variant="ghost"
          size="sm"
          disabled={disabled}
          aria-label={t("toolPacks.remove", { name: label })}
          onClick={onRemove}
        >
          {t("toolPacks.removeAction")}
        </Button>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button
          ignoreTitleCase
          size="sm"
          variant="outline"
          disabled={disabled}
          onClick={(event) => onReview(event.currentTarget)}
        >
          {t("toolPacks.review")}
        </Button>
        <Button
          ignoreTitleCase
          size="sm"
          variant="ghost"
          disabled={disabled || (!name && (!pack.data || pack.isError))}
          onClick={() =>
            navigate(packProjectPath(reference.project_id, harnessId))
          }
        >
          {t("toolPacks.openPack")}
        </Button>
      </div>
    </li>
  );
}

function PackReview({
  projectId,
  harnessId,
  previous,
  agent,
  disabled,
  onAccept,
}: {
  projectId: string;
  harnessId: string;
  previous?: ToolPackReference;
  agent?: FlowType;
  disabled?: boolean;
  onAccept: (reference: ToolPackReference) => void;
}) {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const pack = useProjectToolPack({ projectId });
  const before = previous ? appliedPackTools(agent, previous) : [];
  if (pack.isError)
    return (
      <div role="alert" className="space-y-3 py-4 text-sm">
        <p>{t("toolPacks.unavailable")}</p>
        <Button
          ignoreTitleCase
          variant="outline"
          size="sm"
          onClick={() => void pack.refetch()}
        >
          {t("toolPacks.retry")}
        </Button>
      </div>
    );
  if (!pack.data)
    return (
      <p role="status" className="py-4 text-sm">
        {t("toolPacks.loading")}
      </p>
    );
  const manifest = pack.data;
  return (
    <>
      <div className="min-h-0 space-y-4 overflow-y-auto py-2">
        <h3 className="text-lg font-semibold">{manifest.name}</h3>
        <dl className="space-y-2 rounded-md bg-muted p-3 text-xs">
          {previous && (
            <div>
              <dt>{t("toolPacks.reviewedRevision")}</dt>
              <dd className="font-mono">{shortRevision(previous.revision)}</dd>
            </div>
          )}
          <div>
            <dt>{t("toolPacks.packRevision")}</dt>
            <dd className="font-mono">
              {shortRevision(manifest.reference.revision)}
            </dd>
          </div>
        </dl>
        {previous && !before && (
          <p className="text-sm text-muted-foreground">
            {t("toolPacks.previousUnavailable")}
          </p>
        )}
        <ul className="divide-y divide-border">
          {exportChanges(before, manifest.tools).map(
            ({ tool, before: old, status }) => (
              <li key={tool.flow_id} className="space-y-2 py-3">
                <div className="flex items-center justify-between gap-3">
                  <span className="break-words text-sm font-medium">
                    {tool.name}
                  </span>
                  {status && (
                    <span className="text-xs text-muted-foreground">
                      {t(`toolPacks.${status}`)}
                    </span>
                  )}
                </div>
                {old &&
                  status === "updated" &&
                  (old.name !== tool.name ||
                    old.description !== tool.description) && (
                    <p className="break-words text-xs text-muted-foreground">
                      <del>
                        {old.name}: {old.description}
                      </del>
                    </p>
                  )}
                <p className="break-words text-xs text-muted-foreground">
                  {tool.description}
                </p>
                <details className="text-xs">
                  <summary className="cursor-pointer">
                    {t("toolPacks.flowRevision")}
                  </summary>
                  {old && old.revision !== tool.revision && (
                    <p className="font-mono text-muted-foreground">
                      <del>{shortRevision(old.revision)}</del>
                    </p>
                  )}
                  <p className="font-mono">{shortRevision(tool.revision)}</p>
                </details>
                {!!(old?.dependencies?.length || tool.dependencies?.length) && (
                  <details className="text-xs">
                    <summary className="cursor-pointer font-medium">
                      {t("toolPacks.nestedDependencies")}
                    </summary>
                    <p className="mt-2 text-muted-foreground">
                      {t("toolPacks.nestedReviewHelp")}
                    </p>
                    <ul className="mt-2 divide-y divide-border border-l border-border pl-3">
                      {dependencyChanges(
                        before ? (old?.dependencies ?? []) : undefined,
                        status === "removed" ? [] : (tool.dependencies ?? []),
                      ).map(
                        ({
                          tool: dependency,
                          before: prior,
                          status: change,
                        }) => (
                          <li
                            key={dependency.flow_id}
                            className="space-y-2 py-2"
                          >
                            <div className="flex items-center justify-between gap-3">
                              <span className="break-words font-medium">
                                {dependency.name}
                              </span>
                              {change && (
                                <span className="text-muted-foreground">
                                  {t(`toolPacks.${change}`)}
                                </span>
                              )}
                            </div>
                            {prior && prior.name !== dependency.name && (
                              <p>
                                <del>{prior.name}</del>
                              </p>
                            )}
                            {prior?.description &&
                              prior.description !== dependency.description && (
                                <p className="break-words text-muted-foreground">
                                  <del>{prior.description}</del>
                                </p>
                              )}
                            {dependency.description && (
                              <p className="break-words text-muted-foreground">
                                {dependency.description}
                              </p>
                            )}
                            {prior &&
                              prior.revision !== dependency.revision && (
                                <p className="font-mono text-muted-foreground">
                                  <del>{shortRevision(prior.revision)}</del>
                                </p>
                              )}
                            <p className="font-mono">
                              {shortRevision(dependency.revision)}
                            </p>
                            {change !== "removed" && (
                              <Button
                                ignoreTitleCase
                                variant="link"
                                size="sm"
                                aria-label={`${t("toolPacks.openFlow")}: ${dependency.name}`}
                                onClick={() =>
                                  navigate(
                                    `/flow/${encodeURIComponent(dependency.flow_id)}`,
                                  )
                                }
                              >
                                {t("toolPacks.openFlow")}
                              </Button>
                            )}
                          </li>
                        ),
                      )}
                    </ul>
                  </details>
                )}
                {status !== "removed" && (
                  <Button
                    ignoreTitleCase
                    variant="link"
                    size="sm"
                    onClick={() =>
                      navigate(`/flow/${encodeURIComponent(tool.flow_id)}`)
                    }
                  >
                    {t("toolPacks.openFlow")}
                  </Button>
                )}
              </li>
            ),
          )}
        </ul>
        {!manifest.tools.length && (
          <p className="text-sm text-muted-foreground">
            {t("toolPacks.emptyExports")}
          </p>
        )}
      </div>
      <DialogFooter className="border-t border-border pt-4 sm:items-center sm:justify-between">
        <p className="text-xs text-muted-foreground">
          {t("toolPacks.saveHint")}
        </p>
        <div className="flex shrink-0 gap-2">
          <Button
            ignoreTitleCase
            variant="outline"
            size="sm"
            onClick={() => navigate(packProjectPath(projectId, harnessId))}
          >
            {t("toolPacks.openPack")}
          </Button>
          <Button
            ignoreTitleCase
            size="sm"
            disabled={disabled || pack.isFetching}
            onClick={() => onAccept(manifest.reference)}
          >
            {t("toolPacks.accept")}
          </Button>
        </div>
      </DialogFooter>
    </>
  );
}

export function HarnessReturn() {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const harnessId = new URLSearchParams(window.location.search).get(
    "fromHarness",
  );
  return harnessId ? (
    <Button
      ignoreTitleCase
      variant="ghost"
      size="sm"
      onClick={() => navigate(packProjectPath(harnessId))}
    >
      {t("toolPacks.returnHarness")}
    </Button>
  ) : null;
}
