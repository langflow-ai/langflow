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
import useAuthStore from "@/stores/authStore";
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
      className={cn(
        "relative inline-flex size-8 shrink-0 select-none items-center justify-center rounded-full text-xs font-semibold uppercase leading-none text-background",
        active && "shadow-sm",
      )}
      style={{ backgroundColor: authorColor(id) }}
    >
      {initials || <IconComponent name="User" className="size-3.5" />}
      {active && (
        <span className="absolute -bottom-0.5 -right-0.5 size-2.5 rounded-full border border-accent-emerald-foreground bg-status-green ring-2 ring-background" />
      )}
    </span>
  );
}

export default function Collaborators({ className }: { className?: string }) {
  const { t } = useTranslation();
  const isMobile = useIsMobile();
  const activity = useMultiplayerStore((state) => state.activity);
  const ownerId = useFlowStore((state) => state.currentFlow?.user_id);
  const viewer = useAuthStore((state) => state.userData);
  const shares = useGetFlowShares(activity?.flowId);

  if (!activity) return null;

  const unknownAuthor = t("flowHistory.unknownAuthor");
  // The local viewer stays visible while this editor is open. Other editors
  // follow in the order of their most recent edit, then the remaining direct shares.
  const people = new Map<string, Collaborator>();
  if (viewer?.id) {
    people.set(viewer.id, {
      id: viewer.id,
      name: viewer.username ?? unknownAuthor,
      active: true,
    });
  }
  for (const { id, username } of activity.editors) {
    if (id === viewer?.id) continue;
    people.set(id, { id, name: username ?? unknownAuthor, active: true });
  }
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
    <div className={cn("flex shrink-0 items-center gap-1.5", className)}>
      {visible.length > 0 && (
        <ul
          aria-label={t("multiplayer.collaborators")}
          className="isolate flex items-center -space-x-1.5"
        >
          {visible.map((person) => {
            const label = t("multiplayer.collaboratorStatus", {
              name: person.name,
              status: status(person.active),
            });
            return (
              <li
                key={person.id}
                className="relative flex first:z-[3] [&:nth-child(2)]:z-[2] hover:z-10"
              >
                <span
                  role="img"
                  aria-label={label}
                  title={label}
                  className="flex rounded-full bg-background ring-2 ring-background motion-safe:transition-transform motion-safe:hover:-translate-y-0.5"
                >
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
              className="size-8 rounded-full border border-border bg-muted/60 text-muted-foreground hover:border-foreground/20 hover:bg-muted hover:text-foreground aria-expanded:bg-muted aria-expanded:text-foreground"
              aria-label={moreLabel}
              title={moreLabel}
            >
              <IconComponent name="Ellipsis" aria-hidden="true" />
            </Button>
          </PopoverTrigger>
          <PopoverContent
            align="end"
            aria-label={moreLabel}
            sideOffset={8}
            className="max-h-80 w-64 max-w-[calc(100vw-2rem)] overflow-y-auto rounded-xl p-1.5 text-sm shadow-lg"
          >
            {shares.isError && (
              <p className="px-2 py-1 text-muted-foreground">
                {t("multiplayer.sharesUnavailable")}
              </p>
            )}
            {(remaining.length > 0 || otherShares.length > 0) && (
              <ul className="divide-y divide-border/60">
                {remaining.map((person) => (
                  <li
                    key={person.id}
                    className="flex min-w-0 items-center gap-2.5 px-2 py-1.5"
                  >
                    <CollaboratorAvatar {...person} />
                    <span
                      className="min-w-0 flex-1 truncate text-xs font-medium"
                      title={person.name}
                    >
                      {person.name}
                    </span>
                    {person.id === ownerId && (
                      <span className="rounded-md bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                        {t("multiplayer.flowOwner")}
                      </span>
                    )}
                    <span
                      className={cn(
                        "shrink-0 text-[10px]",
                        person.active
                          ? "rounded-full bg-accent-emerald px-1.5 py-0.5 font-semibold text-accent-emerald-foreground"
                          : "text-muted-foreground",
                      )}
                    >
                      {status(person.active)}
                    </span>
                  </li>
                ))}
                {otherShares.map((share) => (
                  <li
                    key={share.id}
                    className="flex min-w-0 items-center gap-2.5 px-2 py-1.5"
                  >
                    <span
                      aria-hidden="true"
                      className="flex size-8 shrink-0 items-center justify-center rounded-full border bg-muted/60 text-muted-foreground"
                    >
                      <IconComponent
                        name={share.scope === "public" ? "Link2" : "Users"}
                        className="size-3.5"
                      />
                    </span>
                    <span className="min-w-0 truncate text-xs font-medium">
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
