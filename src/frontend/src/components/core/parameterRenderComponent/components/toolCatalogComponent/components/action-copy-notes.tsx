import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { ActionCopyNote } from "../tool-catalog.types";

export function ActionCopyNotes({
  notes,
  onTurnOff,
  onDismiss,
}: {
  notes: ActionCopyNote[];
  onTurnOff: (note: ActionCopyNote) => void;
  onDismiss: (note: ActionCopyNote) => void;
}) {
  const { t } = useTranslation();
  if (notes.length === 0) return null;

  return (
    <ul
      className="flex max-h-40 flex-col gap-1 overflow-y-auto"
      aria-live="polite"
    >
      {notes.map((note) => (
        <li
          key={`${note.sourceId}-${note.tag}-${note.copy.id}`}
          className="flex min-w-0 flex-col gap-1 rounded-md bg-muted px-2 py-1.5 text-xs"
        >
          <span className="[overflow-wrap:anywhere]">
            {t("toolCatalog.copyStillOn", {
              action: note.actionName,
              copy: note.copy.label,
            })}
          </span>
          <span className="flex flex-wrap gap-1">
            <Button
              variant="outline"
              size="xs"
              onClick={() => onTurnOff(note)}
              className="max-w-full"
              title={t("toolCatalog.turnOffThere", { copy: note.copy.label })}
            >
              <span className="truncate">
                {t("toolCatalog.turnOffThere", { copy: note.copy.label })}
              </span>
            </Button>
            <Button variant="ghost" size="xs" onClick={() => onDismiss(note)}>
              {t("toolCatalog.dismiss")}
            </Button>
          </span>
        </li>
      ))}
    </ul>
  );
}
