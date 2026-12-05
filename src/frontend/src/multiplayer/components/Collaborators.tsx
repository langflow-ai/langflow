import { useTranslation } from "react-i18next";
import IconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useGetFlowShares } from "@/controllers/API/queries/flows/use-get-flow-shares";
import { useIsMobile } from "@/hooks/use-mobile";
import useFlowStore from "@/stores/flowStore";
import useMultiplayerStore from "@/stores/multiplayerStore";
import { authorColor } from "@/utils/author-color";
import { cn } from "@/utils/utils";

type Collaborator = {
  id: string;
  name: string;
  active: boolean;
};

function CollaboratorAvatar({ id, name, active }: Collaborator) {
  const parts = name.match(/[\p{L}\p{N}]+/gu) ?? [];
  const first = Array.from(parts[0] ?? "");
  const last = Array.from(parts.at(-1) ?? "");
  const initials =
    parts.length > 1 ? first[0] + last[0] : first.slice(0, 2).join("");

  return (
    <span
      aria-hidden="true"
      className="relative inline-flex size-7 shrink-0 items-center justify-center rounded-full border text-[10px] font-semibold uppercase text-foreground"
      style={{
        backgroundColor: authorColor(id, 0.18),
        borderColor: authorColor(id, 0.45),
      }}
    >
      {initials || <IconComponent name="User" className="size-3.5" />}
      {active && (
        <span className="absolute -bottom-0.5 -right-0.5 size-2 rounded-full bg-accent-emerald-foreground ring-2 ring-background" />
      )}
    </span>
  );
}

export default function Collaborators({ className }: { className?: string }) {
  const { t } = useTranslation();
  const isMobile = useIsMobile();
  const activity = useMultiplayerStore((state) => state.activity);
  const ownerId = useFlowStore((state) => state.currentFlow?.user_id);
  const shares = useGetFlowShares(activity?.flowId);

  if (!activity) return null;

  const unknownAuthor = t("flowHistory.unknownAuthor");
  // Activity already orders editors by their most recent edit. A Map keeps
  // that order when a direct share fills in an editor's display name.
  const people = new Map<string, Collaborator>(
    activity.editors.map(({ id, username }) => [
      id,
      { id, name: username ?? unknownAuthor, active: true },
    ]),
  );
  const otherShares = [];
  for (const share of shares.data ?? []) {
    if (share.scope === "private") continue;
    if (share.scope !== "user" || !share.target_id) {
      otherShares.push(share);
      continue;
    }
    const id = share.target_id;
    const editor = people.get(id);
    people.set(id, {
      id,
      name: share.target_name ?? editor?.name ?? unknownAuthor,
      active: editor?.active ?? false,
    });
  }

  const ordered = [...people.values()];
  const limit = isMobile ? 2 : 3;
  const visible = ordered.slice(0, limit);
  const remaining = ordered.slice(limit);
  const hasOverflow =
    remaining.length > 0 || otherShares.length > 0 || shares.isError;
  if (visible.length === 0 && !hasOverflow) return null;

  const moreLabel = t("multiplayer.moreCollaborators");
  const status = (active: boolean) =>
    t(active ? "multiplayer.activeEditor" : "multiplayer.inactiveEditor");

  return (
    <div className={cn("flex shrink-0 items-center gap-1", className)}>
      {visible.length > 0 && (
        <ul
          aria-label={t("multiplayer.collaborators")}
          className="flex items-center gap-1"
        >
          {visible.map((person) => {
            const label = t("multiplayer.collaboratorStatus", {
              name: person.name,
              status: status(person.active),
            });
            return (
              <li key={person.id} className="flex">
                <span role="img" aria-label={label} title={label}>
                  <CollaboratorAvatar {...person} />
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {hasOverflow && (
        <Popover>
          <PopoverTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              className="size-7 rounded-full"
              aria-label={moreLabel}
              title={moreLabel}
            >
              <IconComponent name="Ellipsis" aria-hidden="true" />
            </Button>
          </PopoverTrigger>
          <PopoverContent
            align="end"
            aria-label={moreLabel}
            className="max-h-80 w-64 overflow-y-auto p-2 text-sm"
          >
            {shares.isError && (
              <p className="px-2 py-1 text-muted-foreground">
                {t("multiplayer.sharesUnavailable")}
              </p>
            )}
            {(remaining.length > 0 || otherShares.length > 0) && (
              <ul>
                {remaining.map((person) => (
                  <li
                    key={person.id}
                    className="flex min-w-0 items-center gap-2 px-2 py-1"
                  >
                    <CollaboratorAvatar {...person} />
                    <span
                      className="min-w-0 flex-1 truncate"
                      title={person.name}
                    >
                      {person.name}
                    </span>
                    {person.id === ownerId && (
                      <span className="text-xs text-muted-foreground">
                        {t("multiplayer.flowOwner")}
                      </span>
                    )}
                    <span
                      className={cn(
                        "text-xs",
                        person.active ? "font-medium" : "text-muted-foreground",
                      )}
                    >
                      {status(person.active)}
                    </span>
                  </li>
                ))}
                {otherShares.map((share) => (
                  <li
                    key={share.id}
                    className="flex min-w-0 items-center gap-2 px-2 py-1"
                  >
                    <IconComponent
                      name={share.scope === "public" ? "Link2" : "Users"}
                      className="size-4 shrink-0"
                      aria-hidden="true"
                    />
                    <span className="min-w-0 truncate">
                      {share.scope === "public"
                        ? t("sharing.scope.public")
                        : (share.target_name ?? t("multiplayer.unknownShare"))}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </PopoverContent>
        </Popover>
      )}
    </div>
  );
}
