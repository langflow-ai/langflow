import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import {
  ChipTabs,
  HeaderCreateButton,
  HeaderSearch,
  PAGE_CONTAINER,
  ShellHeader,
} from "@/components/core/shellHeader";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import {
  type Agent,
  useGetAgents,
  usePatchAgentProfile,
} from "@/controllers/API/queries/agents";
import { useGetSchedules } from "@/controllers/API/queries/schedules";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { cn } from "@/utils/utils";
import AgentAvatar from "./components/agent-avatar";
import AgentProfileDialog from "./components/agent-profile-dialog";

function AgentCard({
  agent,
  scheduleCount,
  onEdit,
}: {
  agent: Agent;
  scheduleCount: number;
  onEdit: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const { mutate: patchProfile } = usePatchAgentProfile();
  const toggle = (field: "pinned" | "hidden") =>
    patchProfile({ agentId: agent.id, profile: { [field]: !agent[field] } });

  return (
    <div
      className={cn(
        "group flex flex-col gap-4 rounded-2xl border bg-background p-5 transition-shadow hover:shadow-md",
        agent.hidden && "opacity-60",
      )}
      data-testid={`agents-manage-card-${agent.id}`}
    >
      <div className="flex items-start justify-between gap-3">
        <AgentAvatar seed={agent.id} picture={agent.avatar_picture} size={64} />
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="iconMd"
              aria-label={t("agentsManage.options", {
                name: agent.display_name,
              })}
              data-testid={`agents-manage-menu-${agent.id}`}
            >
              <ForwardedIconComponent name="Ellipsis" className="h-4 w-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-48">
            <DropdownMenuItem onSelect={onEdit}>
              <ForwardedIconComponent name="Palette" className="mr-2 h-4 w-4" />
              {t("agents.chat.editPersona")}
            </DropdownMenuItem>
            <DropdownMenuItem
              onSelect={() =>
                navigate("/scheduled", { state: { newForFlow: agent.id } })
              }
            >
              <ForwardedIconComponent
                name="CalendarClock"
                className="mr-2 h-4 w-4"
              />
              {t("agentsManage.schedule")}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => navigate(`/flow/${agent.id}`)}>
              <ForwardedIconComponent
                name="Workflow"
                className="mr-2 h-4 w-4"
              />
              {t("agents.chat.openCanvas")}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={() => toggle("pinned")}>
              <ForwardedIconComponent
                name={agent.pinned ? "PinOff" : "Pin"}
                className="mr-2 h-4 w-4"
              />
              {agent.pinned ? t("agentsManage.unpin") : t("agentsManage.pin")}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => toggle("hidden")}>
              <ForwardedIconComponent
                name={agent.hidden ? "Eye" : "EyeOff"}
                className="mr-2 h-4 w-4"
              />
              {agent.hidden
                ? t("agentsManage.showInMessages")
                : t("agentsManage.hideFromMessages")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex items-center gap-1.5">
          <h2 className="truncate font-semibold">{agent.display_name}</h2>
          {agent.pinned && (
            <ForwardedIconComponent
              name="Pin"
              className="h-3.5 w-3.5 shrink-0 text-muted-foreground"
            />
          )}
        </div>
        <p className="line-clamp-2 text-sm text-muted-foreground">
          {agent.tagline || agent.description || t("agentsManage.noTagline")}
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
        <span className="flex items-center gap-1 truncate">
          <ForwardedIconComponent name="Workflow" className="h-3 w-3" />
          {agent.flow_name}
        </span>
        {scheduleCount > 0 && (
          <span className="flex items-center gap-1">
            <ForwardedIconComponent name="CalendarClock" className="h-3 w-3" />
            {t("agentsManage.scheduleCount", { count: scheduleCount })}
          </span>
        )}
      </div>

      <Button
        variant="outline"
        size="sm"
        onClick={() => navigate(`/agents/${agent.id}`)}
        data-testid={`agents-manage-chat-${agent.id}`}
      >
        <ForwardedIconComponent
          name="MessageCircle"
          className="mr-1.5 h-4 w-4"
        />
        {t("agentsManage.chat")}
      </Button>
    </div>
  );
}

/** /agents — every agent in one place: look, visibility, schedules, chat. */
export default function AgentsManagePage() {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const [tab, setTab] = useState<"all" | "hidden">("all");
  const [search, setSearch] = useState("");
  const { data: fetched = [], isLoading } = useGetAgents({
    includeHidden: tab === "hidden",
  });
  const query = search.trim().toLowerCase();
  const agents = fetched.filter(
    (agent) =>
      (tab === "all" ? !agent.hidden : agent.hidden) &&
      (!query ||
        [agent.display_name, agent.tagline, agent.flow_name, agent.description]
          .filter(Boolean)
          .some((text) => text!.toLowerCase().includes(query))),
  );
  const startNewAgent = () =>
    navigate("/chat", { state: { fresh: Date.now(), intent: "agent" } });
  const { data: schedules = [] } = useGetSchedules();
  const [editing, setEditing] = useState<Agent | null>(null);

  useDocumentTitle(t("shell.agents"));

  const scheduleCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const schedule of schedules) {
      counts[schedule.flow_id] = (counts[schedule.flow_id] ?? 0) + 1;
    }
    return counts;
  }, [schedules]);

  return (
    <div
      className="flex h-full w-full flex-col overflow-y-auto"
      data-testid="agents-manage"
    >
      <div className={PAGE_CONTAINER}>
        <ShellHeader
          left={
            <ChipTabs
              value={tab}
              onChange={setTab}
              tabs={[
                { value: "all", label: t("agentsManage.tabAll") },
                { value: "hidden", label: t("agentsManage.tabHidden") },
              ]}
            />
          }
          right={
            <>
              <HeaderSearch
                value={search}
                onChange={setSearch}
                placeholder={t("agentsManage.search")}
                testId="agents-manage-search"
              />
              <HeaderCreateButton
                label={t("shell.newAgent")}
                onClick={startNewAgent}
                testId="agents-manage-new"
              />
            </>
          }
        />
        <div className="sr-only">
          <h1>{t("shell.agents")}</h1>
          <p>{t("agentsManage.subtitle")}</p>
        </div>

        {isLoading ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {Array.from({ length: 3 }).map((_, i) => (
              <Skeleton key={i} className="h-60 rounded-2xl" />
            ))}
          </div>
        ) : agents.length === 0 && (query || tab === "hidden") ? (
          <p className="py-16 text-center text-sm text-muted-foreground">
            {t("agentsManage.noResults")}
          </p>
        ) : agents.length === 0 ? (
          <div className="flex flex-col items-center gap-4 rounded-2xl border border-dashed py-16 text-center">
            <AgentAvatar
              seed="no-agents-yet"
              picture="People/People Avatar-01-07.svg"
              size={72}
            />
            <div className="flex max-w-md flex-col gap-1">
              <h2 className="font-semibold">{t("agentsManage.emptyTitle")}</h2>
              <p className="text-sm text-muted-foreground">
                {t("agentsManage.emptyBody")}
              </p>
            </div>
            <Button onClick={startNewAgent}>{t("shell.newAgent")}</Button>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {agents.map((agent) => (
              <AgentCard
                key={agent.id}
                agent={agent}
                scheduleCount={scheduleCounts[agent.id] ?? 0}
                onEdit={() => setEditing(agent)}
              />
            ))}
          </div>
        )}
      </div>

      {editing && (
        <AgentProfileDialog
          agent={editing}
          open={!!editing}
          onOpenChange={(open) => !open && setEditing(null)}
        />
      )}
    </div>
  );
}
