import { isEqual } from "lodash";
import { Check, X } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import { getAxiosErrorDetail } from "@/controllers/API/helpers/get-axios-error-message";
import type {
  ProjectConfigAction,
  ProjectConfigChange,
} from "@/controllers/API/queries/agentic";
import { usePatchFolders } from "@/controllers/API/queries/folders/use-patch-folders";
import { checkFlowVersion } from "@/hooks/flows/use-check-flow-version";
import type {
  PaginatedFolderType,
  ProjectSaveResult,
} from "@/pages/MainPage/entities";
import useAuthStore from "@/stores/authStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import {
  GHOST_PRIMARY_BUTTON,
  GHOST_SECONDARY_BUTTON,
} from "../helpers/button-styles";
import { formatValue } from "./assistant-flow-edit-card";

export const PROJECT_CHANGED =
  "The project changed since the Assistant proposed this. Ask it again.";

// Applies run one at a time, so each card reads the project after the previous card's save settled
// and its PATCH keeps that save's change.
let applying: Promise<void> = Promise.resolve();

function ChangeRow({ change }: { change: ProjectConfigChange }) {
  const [expanded, setExpanded] = useState(false);
  const before = change.before_text ?? "(not set)";
  const after = change.removed ? "(removed)" : (change.after_text ?? "");
  const isLong = [before, after].some(
    (text) => text.length > 80 || text.includes("\n"),
  );
  const collapsed = isLong && !expanded;

  return (
    <li className="flex flex-col gap-1">
      <span className="text-xs font-medium text-foreground">
        {change.label}
      </span>
      {collapsed ? (
        <div className="flex items-center gap-2 rounded bg-muted/50 px-3 py-2 text-xs font-mono">
          <span className="text-destructive line-through">
            {formatValue(before)}
          </span>
          <span className="text-muted-foreground">-&gt;</span>
          <span className="text-accent-emerald-foreground">
            {formatValue(after)}
          </span>
        </div>
      ) : (
        <div className="flex max-h-72 flex-col gap-1 overflow-auto rounded bg-muted/50 px-3 py-2 text-xs font-mono">
          <span className="whitespace-pre-wrap break-words text-destructive line-through">
            {before}
          </span>
          <span className="text-muted-foreground">-&gt;</span>
          <span className="whitespace-pre-wrap break-words text-accent-emerald-foreground">
            {after}
          </span>
        </div>
      )}
      {isLong && (
        <button
          type="button"
          className="self-start text-xs font-medium text-primary hover:underline"
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? "Show less" : "Show more"}
        </button>
      )}
    </li>
  );
}

/**
 * A harness config edit the Assistant proposed, one row per changed key. Apply saves only these keys
 * onto the project as saved now, with the project save the harness page uses, so every route guard
 * and restore point applies. It saves nothing when a key's saved value is no longer the one the
 * change was computed from.
 */
export function ProjectConfigCard({
  action,
  onResolve,
}: {
  action: ProjectConfigAction;
  onResolve: (status: "applied" | "dismissed") => void;
}) {
  const { t } = useTranslation();
  const [error, setError] = useState<string | null>(null);
  const [isApplying, setIsApplying] = useState(false);
  const [saved, setSaved] = useState<ProjectSaveResult | null>(null);
  const { mutateAsync: saveProject } = usePatchFolders();

  const apply = () => {
    setIsApplying(true);
    setError(null);
    applying = applying.then(applyChanges);
  };

  const applyChanges = async () => {
    try {
      const { data } = await api.get<PaginatedFolderType>(
        `${getURL("PROJECTS")}/${action.project_id}`,
        { params: { page: 1, size: 1 } },
      );
      const config: Record<string, unknown> = {
        ...data.folder.project_config,
      };
      if (
        action.changes.some(
          ({ key, before }) => !isEqual(config[key] ?? null, before ?? null),
        )
      ) {
        setError(PROJECT_CHANGED);
        return;
      }
      for (const change of action.changes) {
        if (change.removed) delete config[change.key];
        else config[change.key] = change.after;
      }
      setSaved(
        await saveProject({
          folderId: action.project_id,
          data: { project_config: config },
        }),
      );
      // A save that rewrote the open flow moved its version token. The check adopts the saved
      // version, so the next autosave does not collide with it.
      const flowId = useFlowsManagerStore.getState().currentFlowId;
      if (flowId) {
        await checkFlowVersion(
          flowId,
          useAuthStore.getState().userData?.id ?? null,
        );
      }
      onResolve("applied");
    } catch (err) {
      setError(getAxiosErrorDetail(err, t("harness.saveFailed")));
    } finally {
      setIsApplying(false);
    }
  };

  if (action.status === "dismissed") return null;

  return (
    <div className="mt-3 max-w-[80%] rounded-lg border border-border bg-muted/30 p-4">
      <span className="mb-3 block text-xs font-semibold text-foreground">
        Proposed Changes to {action.project_name}
      </span>
      <div className="flex flex-col gap-2">
        <ul className="flex flex-col gap-2">
          {action.changes.map((change, index) => (
            <ChangeRow key={index} change={change} />
          ))}
        </ul>
        {error && <p className="text-xs text-destructive">{error}</p>}
        {action.status === "pending" ? (
          <div className="flex items-center gap-2">
            <button
              type="button"
              className={GHOST_PRIMARY_BUTTON}
              onClick={apply}
              disabled={isApplying}
            >
              <Check className="h-3 w-3" />
              Apply
            </button>
            <button
              type="button"
              className={GHOST_SECONDARY_BUTTON}
              onClick={() => onResolve("dismissed")}
              disabled={isApplying}
            >
              <X className="h-3 w-3" />
              Dismiss
            </button>
          </div>
        ) : (
          <div className="flex flex-col gap-1 text-xs">
            <div className="flex h-7 items-center gap-1 font-medium text-accent-emerald-foreground">
              <Check className="h-3 w-3" />
              Applied
            </div>
            {!!saved?.fields_skipped && (
              <p className="text-muted-foreground">
                {t("harness.fieldsKept", { count: saved.fields_skipped })}
              </p>
            )}
            {!!saved?.flows_locked && (
              <p className="text-muted-foreground">
                {t("harness.lockedFlows", { count: saved.flows_locked })}
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
