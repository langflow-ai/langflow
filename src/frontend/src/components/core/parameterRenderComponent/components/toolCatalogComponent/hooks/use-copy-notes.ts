import { useCallback, useMemo, useState } from "react";
import { getActionKey, hasActionOn } from "../helpers/action-copies";
import type {
  ActionCopyNote,
  ToolActionRow,
  ToolCopy,
} from "../tool-catalog.types";

const isSameNote = (a: ActionCopyNote, b: ActionCopyNote) =>
  a.sourceId === b.sourceId && a.tag === b.tag && a.copy.id === b.copy.id;

/**
 * Notes for actions just switched off in one copy that are still on in
 * another copy of the same component. A note goes away by itself once the
 * other copy has the action off, or the action is switched on again.
 */
export function useCopyNotes(copies: ToolCopy[]) {
  const [notes, setNotes] = useState<ActionCopyNote[]>([]);

  const recordActionChanges = useCallback(
    (
      sourceId: string,
      componentType: string,
      previous: ToolActionRow[],
      next: ToolActionRow[],
    ) => {
      const wasOn = new Set(previous.filter((a) => a.status).map(getActionKey));
      const others = copies.filter(
        (copy) => copy.id !== sourceId && copy.componentType === componentType,
      );
      const added = next
        .filter((a) => !a.status && wasOn.has(getActionKey(a)))
        .flatMap((action) =>
          others
            .filter((copy) => hasActionOn(copy, getActionKey(action)))
            .map((copy) => ({
              sourceId,
              tag: getActionKey(action),
              actionName: action.name,
              copy,
            })),
        );
      const stillOff = new Set(next.filter((a) => !a.status).map(getActionKey));
      setNotes((current) => [
        ...current.filter(
          (note) =>
            note.sourceId !== sourceId ||
            (stillOff.has(note.tag) && !added.some((a) => isSameNote(a, note))),
        ),
        ...added,
      ]);
    },
    [copies],
  );

  const dismissNote = useCallback(
    (note: ActionCopyNote) =>
      setNotes((current) => current.filter((n) => !isSameNote(n, note))),
    [],
  );

  const visibleNotes = useMemo(
    () =>
      notes.flatMap((note) => {
        const copy = copies.find((c) => c.id === note.copy.id);
        return copy && hasActionOn(copy, note.tag) ? [{ ...note, copy }] : [];
      }),
    [notes, copies],
  );

  return { notes: visibleNotes, recordActionChanges, dismissNote };
}
