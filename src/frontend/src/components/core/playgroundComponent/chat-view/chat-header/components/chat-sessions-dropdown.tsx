import { useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/utils/utils";
import { useGetFlowId } from "../../../hooks/use-get-flow-id";
import { useSessionLabels } from "../hooks/use-session-labels";
import {
  type SessionsPagination,
  ShowMoreSessions,
} from "./show-more-sessions";

interface ChatSessionsDropdownProps {
  sessions: string[];
  sessionsPagination: SessionsPagination;
  onNewChat?: () => void;
  onSessionSelect?: (sessionId: string) => void;
  currentSessionId?: string;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  showApiSessions?: boolean;
  onShowApiSessionsChange?: (show: boolean) => void;
}

export function ChatSessionsDropdown({
  sessions,
  sessionsPagination,
  onNewChat,
  onSessionSelect,
  currentSessionId,
  open: controlledOpen,
  onOpenChange: controlledOnOpenChange,
  showApiSessions = false,
  onShowApiSessionsChange,
}: ChatSessionsDropdownProps) {
  const { t } = useTranslation();
  const currentFlowId = useGetFlowId();
  const sessionLabels = useSessionLabels(currentFlowId, sessions);
  const hasSessions: boolean = sessions.length > 0;
  const [internalOpen, setInternalOpen] = useState(false);

  // Use controlled state if provided, otherwise use internal state
  const open = controlledOpen !== undefined ? controlledOpen : internalOpen;
  const setOpen = controlledOnOpenChange || setInternalOpen;

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon"
          className="h-8 w-8 rounded"
          aria-label={t("playgroundComponent.chatSessions")}
          data-testid="session-selector-trigger"
        >
          <ForwardedIconComponent name="ListRestart" className="h-4 w-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-56 p-0">
        {hasSessions ? (
          <>
            <div className="max-h-[320px] overflow-y-auto p-1">
              <DropdownMenuGroup>
                {sessions.map((session) => (
                  <DropdownMenuItem
                    key={session}
                    className={cn(
                      "gap-2 text-sm",
                      currentSessionId === session && "font-semibold bg-accent",
                    )}
                    onSelect={() => {
                      onSessionSelect?.(session);
                      setOpen(false);
                    }}
                  >
                    {session === currentFlowId
                      ? t("chat.defaultSession")
                      : (sessionLabels.get(session) ?? session)}
                  </DropdownMenuItem>
                ))}
                <ShowMoreSessions pagination={sessionsPagination} asMenuItem />
              </DropdownMenuGroup>
            </div>
            <DropdownMenuSeparator className="!my-0" />
            <div className="p-1">
              <DropdownMenuGroup>
                <DropdownMenuCheckboxItem
                  checked={showApiSessions}
                  onSelect={(event) => event.preventDefault()}
                  onCheckedChange={onShowApiSessionsChange}
                >
                  {t("chat.showApiSessions")}
                </DropdownMenuCheckboxItem>
                <DropdownMenuItem
                  className="gap-2 text-sm"
                  onSelect={() => {
                    onNewChat?.();
                    setOpen(false);
                  }}
                >
                  <ForwardedIconComponent name="Plus" className="h-4 w-4" />
                  {t("chat.newChat")}
                </DropdownMenuItem>
              </DropdownMenuGroup>
            </div>
          </>
        ) : (
          <div className="p-1">
            <DropdownMenuCheckboxItem
              checked={showApiSessions}
              onSelect={(event) => event.preventDefault()}
              onCheckedChange={onShowApiSessionsChange}
            >
              {t("chat.showApiSessions")}
            </DropdownMenuCheckboxItem>
            <DropdownMenuItem
              className="gap-2 text-sm"
              onSelect={() => {
                onNewChat?.();
                setOpen(false);
              }}
            >
              <ForwardedIconComponent name="Plus" className="h-4 w-4" />
              {t("chat.newChat")}
            </DropdownMenuItem>
          </div>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
