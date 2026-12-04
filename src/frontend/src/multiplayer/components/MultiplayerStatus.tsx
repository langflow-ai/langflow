import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import useAlertStore from "@/stores/alertStore";
import useMultiplayerStore from "@/stores/multiplayerStore";
import type { RecordedOperation } from "@/types/flow/revision";
import { summarizeOperations } from "@/utils/flow-operations/describe";
import { flowNames } from "@/utils/flow-operations/names";
import type { FailedEdit } from "../session";

/** A failed edit's operations, in the shape the history describer reads. */
function recorded(failed: FailedEdit): RecordedOperation[] {
  return failed.edit.operations.map(
    (operation) =>
      ({
        revision: failed.edit.baseRevision,
        actor: { id: null, username: null },
        request_id: "",
        operation,
      }) as unknown as RecordedOperation,
  );
}

/**
 * The session's state on the canvas: a note when edits cannot reach the
 * server, and the failed-edits queue, where the user reviews each edit that
 * no longer applies, applies it again, or copies the flow with them applied.
 */
export default function MultiplayerStatus() {
  const { t } = useTranslation();
  const session = useMultiplayerStore((state) => state.session);
  const snapshot = useMultiplayerStore((state) => state.snapshot);
  const [open, setOpen] = useState(true);
  const [copying, setCopying] = useState(false);
  const failed = snapshot?.failed ?? [];
  // Name nodes from the local copy that still held each edit: the node an
  // edit failed on is often one another user deleted.
  const describe = useMemo(() => {
    const byEdit = new Map<number, string>();
    for (const entry of failed) {
      const names = flowNames(JSON.parse(entry.seen));
      byEdit.set(
        entry.edit.id,
        summarizeOperations(recorded(entry), t, { names }),
      );
    }
    return byEdit;
  }, [failed, t]);

  if (!session || !snapshot) return null;
  const notice =
    snapshot.status === "offline"
      ? t("multiplayer.offline")
      : snapshot.status === "read_only"
        ? t("multiplayer.readOnly", { reason: snapshot.problem ?? "" })
        : null;
  if (!notice && failed.length === 0) return null;

  const copy = async () => {
    setCopying(true);
    try {
      const name = await session.copyWithFailedEdits();
      if (name) {
        useAlertStore
          .getState()
          .setSuccessData({ title: t("multiplayer.copySaved", { name }) });
      }
    } catch {
      useAlertStore
        .getState()
        .setErrorData({ title: t("multiplayer.copyFailed") });
    } finally {
      setCopying(false);
    }
  };

  return (
    <div
      className="pointer-events-auto absolute bottom-4 left-4 z-40 flex max-w-[360px] flex-col gap-2 rounded-md border border-border bg-background p-3 text-sm shadow-sm"
      data-testid="multiplayer-status"
    >
      {notice && (
        <div className="flex items-center gap-2 text-muted-foreground">
          <ForwardedIconComponent
            name="CloudOff"
            className="h-4 w-4 shrink-0"
          />
          <span>{notice}</span>
        </div>
      )}
      {failed.length > 0 && (
        <>
          <button
            type="button"
            className="flex items-center gap-2 text-left font-medium"
            onClick={() => setOpen(!open)}
            data-testid="failed-edits-toggle"
          >
            <ForwardedIconComponent
              name="TriangleAlert"
              className="h-4 w-4 shrink-0 text-destructive"
            />
            <span className="flex-1">
              {t("multiplayer.failedEdits", { count: failed.length })}
            </span>
            <ForwardedIconComponent
              name={open ? "ChevronDown" : "ChevronUp"}
              className="h-4 w-4 shrink-0"
            />
          </button>
          {open && (
            <>
              <ul
                className="flex max-h-60 flex-col gap-2 overflow-y-auto"
                data-testid="failed-edits"
              >
                {failed.map((entry, index) => (
                  <li
                    key={entry.edit.id}
                    className="flex flex-col gap-1 rounded border border-border p-2"
                  >
                    <span>
                      {entry.edit.kind === "edit"
                        ? describe.get(entry.edit.id)
                        : t(
                            entry.edit.kind === "undo"
                              ? "multiplayer.failedUndo"
                              : "multiplayer.failedRedo",
                            { summary: describe.get(entry.edit.id) },
                          )}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {entry.reason}
                    </span>
                    <div className="flex gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => session.retryFailed(index)}
                      >
                        {t("multiplayer.applyAgain")}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => session.dismissFailed(index)}
                      >
                        {t("multiplayer.dismiss")}
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  onClick={copy}
                  disabled={copying}
                  data-testid="failed-edits-copy"
                >
                  {t("multiplayer.copyWithEdits")}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => session.dismissFailed()}
                >
                  {t("multiplayer.dismissAll")}
                </Button>
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
