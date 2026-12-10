import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import {
  type Agent,
  usePatchAgentProfile,
} from "@/controllers/API/queries/agents";
import useAlertStore from "@/stores/alertStore";
import { cn } from "@/utils/utils";
import AgentAvatar from "./agent-avatar";
import { AGENT_PICTURES, resolvePicture } from "./avatar-pictures";

const MAX_STARTER_PROMPTS = 4;

interface AgentProfileDialogProps {
  agent: Agent;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const inputClass =
  "w-full rounded-md border bg-background px-3 py-2 text-sm outline-none focus-visible:ring-1 focus-visible:ring-ring";

const pickerClass =
  "flex items-center justify-center rounded-full p-0.5 ring-offset-2 ring-offset-background transition-shadow hover:ring-2 hover:ring-muted-foreground/30";

export default function AgentProfileDialog({
  agent,
  open,
  onOpenChange,
}: AgentProfileDialogProps) {
  const { t } = useTranslation();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const { mutate: patchProfile, isPending } = usePatchAgentProfile();

  const initialPicture = () => resolvePicture(agent.id, agent.avatar_picture);

  const [displayName, setDisplayName] = useState(agent.display_name);
  const [tagline, setTagline] = useState(agent.tagline ?? "");
  const [picture, setPicture] = useState(initialPicture);
  const [greeting, setGreeting] = useState(agent.greeting ?? "");
  const [prompts, setPrompts] = useState(agent.starter_prompts.join("\n"));
  const [pinned, setPinned] = useState(agent.pinned);

  useEffect(() => {
    if (!open) return;
    setDisplayName(agent.display_name);
    setTagline(agent.tagline ?? "");
    setPicture(initialPicture());
    setGreeting(agent.greeting ?? "");
    setPrompts(agent.starter_prompts.join("\n"));
    setPinned(agent.pinned);
  }, [open, agent]);

  const randomize = () => {
    const pick = <T,>(items: readonly T[]) =>
      items[Math.floor(Math.random() * items.length)];
    setPicture(pick(AGENT_PICTURES));
  };

  const handleSave = () => {
    patchProfile(
      {
        agentId: agent.id,
        profile: {
          display_name: displayName.trim() || null,
          tagline: tagline.trim() || null,
          // Always persist the look shown here, so a seeded default the user
          // accepted cannot drift if the seeding ever changes.
          avatar_picture: picture,
          greeting: greeting.trim() || null,
          starter_prompts: prompts
            .split("\n")
            .map((prompt) => prompt.trim())
            .filter(Boolean)
            .slice(0, MAX_STARTER_PROMPTS),
          pinned,
        },
      },
      {
        onSuccess: () => onOpenChange(false),
        onError: (error) => {
          const detail = (
            error as { response?: { data?: { detail?: unknown } } }
          )?.response?.data?.detail;
          setErrorData({
            title: t("agents.profile.saveError"),
            list: [
              typeof detail === "string"
                ? detail
                : JSON.stringify(detail ?? ""),
            ],
          });
        },
      },
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="agent-profile-dialog">
        <DialogHeader>
          <DialogTitle>{t("agents.profile.title")}</DialogTitle>
          <DialogDescription>
            {t("agents.profile.description")}
          </DialogDescription>
        </DialogHeader>

        <div className="flex max-h-[62vh] flex-col gap-5 overflow-y-auto pr-1">
          <div className="flex items-center gap-4">
            <div className="flex flex-col items-center gap-1.5">
              <AgentAvatar seed={agent.id} picture={picture} size={84} />
              <button
                type="button"
                onClick={randomize}
                className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                data-testid="agent-profile-randomize"
              >
                <ForwardedIconComponent name="Shuffle" className="h-3 w-3" />
                {t("agents.profile.randomize")}
              </button>
            </div>
            <div className="flex flex-1 flex-col gap-2">
              <input
                className={inputClass}
                value={displayName}
                maxLength={80}
                onChange={(event) => setDisplayName(event.target.value)}
                placeholder={t("agents.profile.name")}
                aria-label={t("agents.profile.name")}
                data-testid="agent-profile-name"
              />
              <input
                className={inputClass}
                value={tagline}
                maxLength={160}
                onChange={(event) => setTagline(event.target.value)}
                placeholder={t("agents.profile.tagline")}
                aria-label={t("agents.profile.tagline")}
              />
            </div>
          </div>

          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1 text-xs font-medium text-muted-foreground">
              {t("agents.profile.picture")}
            </legend>
            <div
              className="grid max-h-52 grid-cols-9 gap-1.5 overflow-y-auto p-1"
              data-testid="agent-profile-pictures"
            >
              {AGENT_PICTURES.map((choice) => (
                <button
                  key={choice}
                  type="button"
                  onClick={() => setPicture(choice)}
                  aria-label={choice
                    .split("/")
                    .pop()
                    ?.replace(/\.svg$/, "")}
                  aria-pressed={choice === picture}
                  data-testid={`agent-profile-picture-${choice}`}
                  className={cn(
                    pickerClass,
                    choice === picture && "ring-2 ring-foreground",
                  )}
                >
                  <AgentAvatar seed={agent.id} picture={choice} size={36} />
                </button>
              ))}
            </div>
          </fieldset>

          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-medium text-muted-foreground">
              {t("agents.profile.greeting")}
            </span>
            <textarea
              className={cn(inputClass, "min-h-[64px] resize-y")}
              value={greeting}
              maxLength={1000}
              onChange={(event) => setGreeting(event.target.value)}
              placeholder={t("agents.profile.greetingPlaceholder")}
            />
          </label>

          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-medium text-muted-foreground">
              {t("agents.profile.starterPrompts")}
            </span>
            <textarea
              className={cn(inputClass, "min-h-[80px] resize-y")}
              value={prompts}
              onChange={(event) => setPrompts(event.target.value)}
              placeholder={t("agents.profile.starterPromptsPlaceholder")}
            />
          </label>

          <label className="flex items-center justify-between gap-3">
            <span className="text-sm">{t("agents.profile.pin")}</span>
            <Switch checked={pinned} onCheckedChange={setPinned} />
          </label>
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            {t("agents.cancel")}
          </Button>
          <Button
            onClick={handleSave}
            loading={isPending}
            data-testid="agent-profile-save"
          >
            {t("agents.save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
