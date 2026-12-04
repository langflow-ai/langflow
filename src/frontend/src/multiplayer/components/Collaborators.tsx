import { useState } from "react";
import { useTranslation } from "react-i18next";
import IconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useGetFlowShares } from "@/controllers/API/queries/flows/use-get-flow-shares";
import useFlowStore from "@/stores/flowStore";
import useMultiplayerStore from "@/stores/multiplayerStore";
import { authorColor } from "@/utils/author-color";

function PersonRow({
  id,
  name,
  active,
  owner,
}: {
  id: string;
  name: string;
  active: boolean;
  owner?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <li className="flex min-w-0 items-center gap-2 py-1">
      <span
        aria-hidden="true"
        className="size-2 shrink-0 rounded-full"
        style={{ backgroundColor: authorColor(id) }}
      />
      <span className="min-w-0 flex-1 truncate" title={name}>
        {name}
      </span>
      {owner && (
        <span className="text-xs text-muted-foreground">
          {t("multiplayer.flowOwner")}
        </span>
      )}
      <span className={active ? "font-medium" : "text-muted-foreground"}>
        {t(active ? "multiplayer.activeEditor" : "multiplayer.inactiveEditor")}
      </span>
    </li>
  );
}

export default function Collaborators() {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const activity = useMultiplayerStore((state) => state.activity);
  const ownerId = useFlowStore((state) => state.currentFlow?.user_id);
  const shares = useGetFlowShares(open ? activity?.flowId : undefined);
  if (!activity) return null;

  const directShares =
    shares.data?.filter((share) => share.scope !== "private") ?? [];
  const editorIds = new Set(activity.editors.map((editor) => editor.id));
  const directUserIds = new Set(
    directShares
      .filter((share) => share.scope === "user")
      .map((share) => share.target_id),
  );
  const otherActiveEditors = activity.editors.filter(
    (editor) => !directUserIds.has(editor.id),
  );
  const nameOrUnknown = (name: string | null | undefined) =>
    name ?? t("flowHistory.unknownAuthor");

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          className="gap-1.5 px-2"
          ignoreTitleCase
        >
          <IconComponent name="Users" aria-hidden="true" />
          {t("multiplayer.collaborators")}
          {activity.editors.length > 0 && (
            <span className="rounded-full bg-muted px-1.5 text-xs">
              {t("multiplayer.activeCount", { count: activity.editors.length })}
            </span>
          )}
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="end"
        className="max-h-80 w-80 overflow-y-auto text-sm"
      >
        <h2 className="mb-1 font-medium">{t("multiplayer.directShares")}</h2>
        {shares.isPending ? (
          <p className="text-muted-foreground">
            {t("multiplayer.loadingShares")}
          </p>
        ) : shares.isError ? (
          <p className="text-muted-foreground">
            {t("multiplayer.sharesUnavailable")}
          </p>
        ) : directShares.length > 0 ? (
          <ul>
            {directShares.map((share) => {
              if (share.scope === "user" && share.target_id) {
                return (
                  <PersonRow
                    key={share.id}
                    id={share.target_id}
                    name={nameOrUnknown(share.target_name)}
                    active={editorIds.has(share.target_id)}
                    owner={share.target_id === ownerId}
                  />
                );
              }
              return (
                <li
                  key={share.id}
                  className="flex min-w-0 items-center gap-2 py-1"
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
              );
            })}
          </ul>
        ) : (
          <p className="text-muted-foreground">
            {t("multiplayer.noVisibleShares")}
          </p>
        )}
        {otherActiveEditors.length > 0 && (
          <>
            <h2 className="mt-3 font-medium">
              {t("multiplayer.recentEditors")}
            </h2>
            <ul>
              {otherActiveEditors.map((editor) => (
                <PersonRow
                  key={editor.id}
                  id={editor.id}
                  name={nameOrUnknown(editor.username)}
                  active
                  owner={editor.id === ownerId}
                />
              ))}
            </ul>
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}
