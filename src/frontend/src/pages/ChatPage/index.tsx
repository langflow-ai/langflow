import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  AGENTS_QUERY_KEY,
  useGetAgents,
} from "@/controllers/API/queries/agents";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useDocumentTitle } from "@/hooks/use-document-title";
import AgentAvatar, {
  type AgentPresence,
} from "@/pages/AgentsPage/components/agent-avatar";
import {
  ChatBubble,
  type ChatTurn,
  Composer,
  useAutoScroll,
} from "@/pages/AgentsPage/components/chat-parts";
import { runAgentCreator } from "@/pages/AgentsPage/helpers/stream";
import { useUtilityStore } from "@/stores/utilityStore";

const ASSISTANT_SEED = "langflow-general-assistant";
// The general platform assistant's own face.
const ASSISTANT_PICTURE = "People/People Avatar-02-08.svg";

interface Shortcut {
  icon: string;
  labelKey: string;
  promptKey: string;
}

const SHORTCUTS: Shortcut[] = [
  {
    icon: "Bot",
    labelKey: "generalChat.shortcutAgent",
    promptKey: "generalChat.promptAgent",
  },
  {
    icon: "CalendarClock",
    labelKey: "generalChat.shortcutSchedule",
    promptKey: "generalChat.promptSchedule",
  },
  {
    icon: "Workflow",
    labelKey: "generalChat.shortcutFlows",
    promptKey: "generalChat.promptFlows",
  },
];

/**
 * /chat — talk to Langflow itself. The assistant builds flows, gives agents a
 * persona and schedules runs, through the same tools the Langflow MCP server
 * exposes, acting as the signed-in user.
 */
function GeneralChat({ initialDraft }: { initialDraft: string }) {
  const { t } = useTranslation();
  const navigate = useCustomNavigate();
  const queryClient = useQueryClient();
  const assistantEnabled = useUtilityStore(
    (state) => state.agenticExperienceEnabled,
  );
  const { data: agents = [] } = useGetAgents();

  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [draft, setDraft] = useState(initialDraft);
  const [focusSignal, setFocusSignal] = useState(initialDraft ? 1 : 0);
  const [presence, setPresence] = useState<AgentPresence>("idle");
  const [progress, setProgress] = useState<string | null>(null);
  const [flowId, setFlowId] = useState<string | undefined>();
  const [sessionId, setSessionId] = useState<string | undefined>();
  const abortRef = useRef<AbortController | null>(null);

  useDocumentTitle(t("shell.newChat"));
  useEffect(() => () => abortRef.current?.abort(), []);
  const scrollRef = useAutoScroll([turns, progress]);

  const send = async (text: string) => {
    const instruction = text.trim();
    if (!instruction || presence !== "idle") return;
    const replyId = `assistant-${Date.now()}`;
    setDraft("");
    setTurns((current) => [
      ...current,
      { id: `user-${Date.now()}`, role: "user", text: instruction },
      { id: replyId, role: "agent", text: "", pending: true },
    ]);
    setPresence("thinking");
    setProgress(t("generalChat.starting"));

    const controller = new AbortController();
    abortRef.current = controller;
    const updateReply = (patch: Partial<ChatTurn>) =>
      setTurns((current) =>
        current.map((turn) =>
          turn.id === replyId ? { ...turn, ...patch } : turn,
        ),
      );

    try {
      await runAgentCreator(
        { instruction, flowId, sessionId },
        {
          onProgress: setProgress,
          onComplete: (result) => {
            setPresence("speaking");
            if (result.flow_id) setFlowId(result.flow_id);
            if (result.session_id) setSessionId(result.session_id);
            updateReply({ text: result.result || t("generalChat.done") });
            // The assistant may have created agents or schedules.
            queryClient.invalidateQueries({ queryKey: AGENTS_QUERY_KEY });
            queryClient.invalidateQueries({ queryKey: ["useGetSchedules"] });
          },
          onError: (message) => updateReply({ text: message, error: true }),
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
      setProgress(null);
      setPresence("idle");
      abortRef.current = null;
    }
  };

  const createdAgent = flowId
    ? agents.find((agent) => agent.id === flowId)
    : undefined;
  const avatar = (size: number) => (
    <AgentAvatar
      seed={ASSISTANT_SEED}
      picture={ASSISTANT_PICTURE}
      size={size}
    />
  );

  const composer = (
    <Composer
      value={draft}
      onChange={setDraft}
      onSend={() => send(draft)}
      onStop={() => abortRef.current?.abort()}
      busy={presence !== "idle"}
      placeholder={t("generalChat.placeholder")}
      autoFocus
      focusSignal={focusSignal}
    />
  );

  if (!assistantEnabled) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-center">
        {avatar(72)}
        <p className="max-w-md text-sm text-muted-foreground">
          {t("generalChat.disabled")}
        </p>
      </div>
    );
  }

  if (turns.length === 0) {
    return (
      <div
        className="flex flex-1 flex-col items-center justify-center px-6 pb-16"
        data-testid="general-chat"
      >
        <div className="flex w-full max-w-3xl flex-col items-center gap-7">
          {avatar(88)}
          <h1 className="text-center text-3xl font-medium">
            {t("generalChat.heroTitle")}
          </h1>
          <div className="w-full">{composer}</div>
          <div className="flex w-full flex-col gap-1 px-2">
            {SHORTCUTS.map((shortcut) => (
              <button
                key={shortcut.labelKey}
                type="button"
                onClick={() => {
                  setDraft(t(shortcut.promptKey));
                  setFocusSignal((value) => value + 1);
                }}
                className="flex items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                data-testid="general-chat-shortcut"
              >
                <ForwardedIconComponent
                  name={shortcut.icon}
                  className="h-4 w-4"
                />
                {t(shortcut.labelKey)}
              </button>
            ))}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full w-full flex-col" data-testid="general-chat">
      <div ref={scrollRef} className="flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-3xl flex-col gap-5 px-6 py-6">
          {turns.map((turn) => (
            <ChatBubble key={turn.id} turn={turn} avatar={avatar(28)} />
          ))}
          {progress && (
            <p
              className="ml-10 animate-pulse text-xs text-muted-foreground"
              data-testid="general-chat-progress"
            >
              {progress}
            </p>
          )}
          {flowId && presence === "idle" && (
            <div
              className="ml-10 flex flex-wrap items-center gap-2 rounded-xl border bg-muted/40 p-3"
              data-testid="general-chat-result"
            >
              {createdAgent && (
                <AgentAvatar
                  seed={createdAgent.id}
                  picture={createdAgent.avatar_picture}
                  size={32}
                />
              )}
              <span className="mr-auto text-sm">
                {createdAgent
                  ? t("agents.creator.ready", {
                      name: createdAgent.display_name,
                    })
                  : t("generalChat.flowSaved")}
              </span>
              {createdAgent && (
                <Button
                  size="sm"
                  onClick={() => navigate(`/agents/${createdAgent.id}`)}
                >
                  <ForwardedIconComponent
                    name="MessageCircle"
                    className="mr-1.5 h-4 w-4"
                  />
                  {t("agents.creator.talk")}
                </Button>
              )}
              <Button
                size="sm"
                variant="outline"
                onClick={() => navigate(`/flow/${flowId}`)}
              >
                <ForwardedIconComponent
                  name="Workflow"
                  className="mr-1.5 h-4 w-4"
                />
                {t("agents.chat.openCanvas")}
              </Button>
            </div>
          )}
        </div>
      </div>
      <div className="mx-auto w-full max-w-3xl shrink-0 px-6 pb-5 pt-2">
        {composer}
      </div>
    </div>
  );
}

export default function ChatPage() {
  const { t } = useTranslation();
  const location = useLocation();
  const state = location.state as { fresh?: number; intent?: string } | null;
  // "New chat" navigates here with a fresh stamp: remount for a clean slate.
  return (
    <GeneralChat
      key={state?.fresh ?? location.key}
      initialDraft={
        state?.intent === "agent" ? t("generalChat.promptAgent") : ""
      }
    />
  );
}
