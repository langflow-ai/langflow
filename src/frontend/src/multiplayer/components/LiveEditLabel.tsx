import { useTranslation } from "react-i18next";
import type { RevisionActor } from "@/types/flow/revision";
import { authorColor } from "@/utils/author-color";

export default function LiveEditLabel({ actor }: { actor: RevisionActor }) {
  const { t } = useTranslation();
  return (
    <span
      className="pointer-events-none absolute -top-7 left-2 z-10 max-w-[calc(100%-1rem)] truncate rounded-full border bg-background px-2 py-0.5 text-xs font-medium text-foreground shadow-sm"
      style={{ borderColor: authorColor(actor.id) }}
    >
      {actor.username ?? t("flowHistory.unknownAuthor")}
    </span>
  );
}
