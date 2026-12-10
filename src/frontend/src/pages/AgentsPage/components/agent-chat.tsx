import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { ShellHeader } from "@/components/core/shellHeader";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  type Agent,
  agentConversationsKey,
  agentHistoryKey,
  useGetAgentConversations,
  useGetAgentHistory,
} from "@/controllers/API/queries/agents";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { runAgent } from "../helpers/stream";
import AgentAvatar, { type AgentPresence } from "./agent-avatar";
import AgentProfileDialog from "./agent-profile-dialog";
import {
  ChatBubble,
  type ChatTurn,
  Composer,
  useAutoScroll,
} from "./chat-parts";

const SESSION_PREFIX = "agent-";

export function newSessionId(): string {
  return `${SESSION_PREFIX}${Date.now()}`;
}

/** Sessions minted here encode their start time; anything else is legacy. */
export function sessionLabel(
  sessionId: string,
  agentId: string,
  labels: { playground: string; conversation: string; scheduled: string },
): string {
  if (sessionId === agentId) return labels.playground;
  // Runs fired by a schedule ("trigger:<trigger>:<event>").
  if (sessionId.startsWith("trigger:")) return labels.scheduled;
  const match = sessionId.match(/^agent-(\d{10,})$/);
  if (match) {
    return new Date(Number(match[1])).toLocaleString(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    });
  }
  return `${labels.conversation} ${sessionId.slice(0, 8)}`;
}

export default function AgentChat({ agent }: { agent: Agent }) {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const queryClient = useQueryClient();

  const location = useLocation();
  // A scheduled run's "Open conversation" lands here on that run's session.
  const requestedSession = (location.state as { sessionId?: string } | null)
    ?.sessionId;
  const [sessionId, setSessionId] = useState(
    () => requestedSession ?? newSessionId(),
  );
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [draft, setDraft] = useState("");
  const [presence, setPresence] = useState<AgentPresence>("idle");
  const [profileOpen, setProfileOpen] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  // Sessions this tab started have no server history to load on first open.
  const freshSessions = useRef(
    new Set<string>(requestedSession ? [] : [sessionId]),
  );

  const { data: conversations = [] } = useGetAgentConversations(agent.id);
  const { data: history } = useGetAgentHistory(
    agent.id,
    freshSessions.current.has(sessionId) ? undefined : sessionId,
  );

  useEffect(() => {
    if (!history || presence !== "idle") return;
    setTurns(
      history
        .filter((message) => message.text)
        .map((message) => ({
          id: message.id,
          role: message.sender === "User" ? "user" : "agent",
          text: message.text,
        })),
    );
    // presence is intentionally excluded: history must not clobber a live reply.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [history]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const scrollRef = useAutoScroll(turns);

  const send = useCallback(
    async (text: string) => {
      const input = text.trim();
      if (!input || presence !== "idle") return;
      const replyId = `reply-${Date.now()}`;
      setDraft("");
      setTurns((current) => [
        ...current,
        { id: `user-${Date.now()}`, role: "user", text: input },
        { id: replyId, role: "agent", text: "", pending: true },
      ]);
      setPresence("thinking");

      const controller = new AbortController();
      abortRef.current = controller;
      const updateReply = (patch: Partial<ChatTurn>) =>
        setTurns((current) =>
          current.map((turn) =>
            turn.id === replyId ? { ...turn, ...patch } : turn,
          ),
        );

      try {
        await runAgent(
          { agentId: agent.id, sessionId, input },
          {
            onText: (reply) => {
              setPresence("speaking");
              updateReply({ text: reply });
            },
            onError: (message) =>
              updateReply({ text: message, error: true, pending: false }),
          },
          controller.signal,
        );
      } catch (error) {
        if (!controller.signal.aborted) {
          updateReply({
            text: error instanceof Error ? error.message : String(error),
            error: true,
          });
        }
      } finally {
        setTurns((current) =>
          current
            .filter((turn) => !(turn.id === replyId && !turn.text))
            .map((turn) =>
              turn.id === replyId ? { ...turn, pending: false } : turn,
            ),
        );
        setPresence("idle");
        abortRef.current = null;
        queryClient.invalidateQueries({
          queryKey: agentConversationsKey(agent.id),
        });
        queryClient.removeQueries({
          queryKey: agentHistoryKey(agent.id, sessionId),
        });
      }
    },
    [agent.id, presence, queryClient, sessionId],
  );

  const startNewConversation = () => {
    abortRef.current?.abort();
    const fresh = newSessionId();
    freshSessions.current.add(fresh);
    setSessionId(fresh);
    setTurns([]);
  };

  const openConversation = (id: string) => {
    if (id === sessionId) return;
    abortRef.current?.abort();
    freshSessions.current.delete(id);
    setTurns([]);
    setSessionId(id);
  };

  const sessionLabels = useMemo(
    () => ({
      playground: t("agents.chat.playgroundSession"),
      conversation: t("agents.chat.conversation"),
      scheduled: t("agents.chat.scheduledRun"),
    }),
    [t],
  );

  const avatarProps = {
    seed: agent.id,
    picture: agent.avatar_picture,
  };
  const isEmpty = turns.length === 0;
  const greeting =
    agent.greeting ||
    t("agents.chat.defaultGreeting", { name: agent.display_name });

  return (
    <div className="flex h-full w-full flex-col" data-testid="agent-chat">
      <ShellHeader
        left={
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                className="flex min-w-0 items-center gap-2 rounded-lg px-2 py-1 text-left transition-colors hover:bg-muted data-[state=open]:bg-muted"
                data-testid="agent-chat-name"
              >
                <AgentAvatar {...avatarProps} size={24} />
                <span className="truncate text-base font-medium">
                  {agent.display_name}
                </span>
                <ForwardedIconComponent
                  name="ChevronDown"
                  className="h-4 w-4 shrink-0 text-muted-foreground"
                />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="w-64">
              {(agent.tagline || agent.description) && (
                <>
                  <DropdownMenuLabel className="line-clamp-2 font-normal text-muted-foreground">
                    {agent.tagline || agent.description}
                  </DropdownMenuLabel>
                  <DropdownMenuSeparator />
                </>
              )}
              <DropdownMenuItem
                onSelect={() => setProfileOpen(true)}
                data-testid="agent-chat-edit-persona"
              >
                <ForwardedIconComponent
                  name="Palette"
                  className="mr-2 h-4 w-4"
                />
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
              <DropdownMenuItem
                onSelect={() => navigate(`/flow/${agent.id}`)}
                data-testid="agent-chat-open-canvas"
              >
                <ForwardedIconComponent
                  name="Workflow"
                  className="mr-2 h-4 w-4"
                />
                {t("agents.chat.openCanvas")}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        }
        right={
          <>
            <ShadTooltip
              content={t("agents.chat.newConversation")}
              side="bottom"
            >
              <Button
                variant="ghost"
                size="iconMd"
                onClick={startNewConversation}
                aria-label={t("agents.chat.newConversation")}
                data-testid="agent-chat-new-conversation"
              >
                <ForwardedIconComponent name="SquarePen" className="h-4 w-4" />
              </Button>
            </ShadTooltip>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-8 rounded-full"
                  data-testid="agent-chat-history"
                >
                  <ForwardedIconComponent
                    name="History"
                    className="mr-1.5 h-4 w-4"
                  />
                  {t("agents.chat.history")}
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="end"
                className="max-h-80 w-64 overflow-y-auto"
              >
                <DropdownMenuItem onSelect={startNewConversation}>
                  <ForwardedIconComponent
                    name="Plus"
                    className="mr-2 h-4 w-4"
                  />
                  {t("agents.chat.newConversation")}
                </DropdownMenuItem>
                {conversations.length > 0 && <DropdownMenuSeparator />}
                {conversations.length > 0 && (
                  <DropdownMenuLabel className="text-xs text-muted-foreground">
                    {t("agents.chat.pastConversations")}
                  </DropdownMenuLabel>
                )}
                {conversations.map((id) => (
                  <DropdownMenuItem
                    key={id}
                    onSelect={() => openConversation(id)}
                    className={id === sessionId ? "font-semibold" : undefined}
                  >
                    {sessionLabel(id, agent.id, sessionLabels)}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        }
      />

      <div ref={scrollRef} className="flex-1 overflow-y-auto">
        {isEmpty ? (
          <div className="mx-auto flex h-full max-w-2xl flex-col items-center justify-center gap-6 px-6 text-center">
            <AgentAvatar {...avatarProps} size={128} />
            <div className="flex flex-col gap-2">
              <h2 className="text-2xl font-semibold">{agent.display_name}</h2>
              <p
                className="whitespace-pre-wrap text-muted-foreground"
                data-testid="agent-chat-greeting"
              >
                {greeting}
              </p>
            </div>
            {agent.starter_prompts.length > 0 && (
              <div className="flex flex-wrap justify-center gap-2">
                {agent.starter_prompts.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => send(prompt)}
                    className="rounded-full border px-3.5 py-1.5 text-sm text-muted-foreground transition-colors hover:border-primary hover:text-foreground"
                    data-testid="agent-chat-starter-prompt"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : (
          <div className="mx-auto flex max-w-3xl flex-col gap-5 px-6 py-6">
            {turns.map((turn) => (
              <ChatBubble
                key={turn.id}
                turn={turn}
                avatar={<AgentAvatar {...avatarProps} size={28} />}
              />
            ))}
          </div>
        )}
      </div>

      <div className="mx-auto w-full max-w-3xl shrink-0 px-6 pb-5 pt-2">
        <Composer
          value={draft}
          onChange={setDraft}
          onSend={() => send(draft)}
          onStop={() => abortRef.current?.abort()}
          busy={presence !== "idle"}
          placeholder={t("agents.chat.placeholder", {
            name: agent.display_name,
          })}
          autoFocus
        />
      </div>

      <AgentProfileDialog
        agent={agent}
        open={profileOpen}
        onOpenChange={setProfileOpen}
      />
    </div>
  );
}
