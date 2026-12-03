import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { StickToBottom, useStickToBottom } from "use-stick-to-bottom";
import { SafariScrollFix } from "@/components/common/safari-scroll-fix";
import { PlaygroundArtifactPanel } from "@/components/core/chatComponents/artifact/playground-artifact-panel";
import { ChatHeader } from "@/components/core/playgroundComponent/chat-view/chat-header/components/chat-header";
import { ChatSidebar } from "@/components/core/playgroundComponent/chat-view/chat-header/components/chat-sidebar";
import { useSendMessage } from "@/components/core/playgroundComponent/chat-view/hooks/use-send-message";
import { useGetFlowId } from "@/components/core/playgroundComponent/hooks/use-get-flow-id";
import { AnimatedConditional } from "@/components/ui/animated-close";
import { useSimpleSidebar } from "@/components/ui/simple-sidebar";
import useFlowStore from "@/stores/flowStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { useUtilityStore } from "@/stores/utilityStore";
import type { FilePreviewType } from "@/types/components";
import { ChatInput } from "../../chat-view/chat-input";
import useDragAndDrop from "../../chat-view/chat-input/hooks/use-drag-and-drop";
import { Messages } from "../../chat-view/chat-messages";
import { useChatHistory } from "../../chat-view/chat-messages/hooks/use-chat-history";
import { shouldForceScrollOnNewMessage } from "../../chat-view/utils/should-force-scroll";
import { useSessionManager } from "../../hooks/use-session-manager";

type FlowPageSlidingContainerContentProps = {
  isFullscreen: boolean;
  setIsFullscreen: (value: boolean) => void;
};

export function FlowPageSlidingContainerContent({
  isFullscreen,
  setIsFullscreen,
}: FlowPageSlidingContainerContentProps) {
  const { t } = useTranslation();
  const currentFlowId = useGetFlowId();
  const { open, setOpen, setWidth } = useSimpleSidebar();
  // Select primitives, not arrays: setNodes recreates nodes/inputs on every
  // node-drag frame, and array subscriptions re-render the whole panel.
  const hasChatInput = useFlowStore((state) =>
    state.inputs.some((input) => input.type === "ChatInput"),
  );
  const chatInputValue = useFlowStore((state) => {
    const chatInput = state.inputs.find((input) => input.type === "ChatInput");
    if (!chatInput) return null;
    const node = state.nodes.find((n) => n.id === chatInput.id);
    if (!node) return null;
    return node.data?.node?.template?.["input_value"]?.value ?? "";
  });
  const isBuilding = useFlowStore((state) => state.isBuilding);
  const openArtifact = usePlaygroundStore((state) => state.openArtifact);
  const setChatValueStore = useUtilityStore((state) => state.setChatValueStore);

  const {
    activeSessionId,
    sessions,
    sessionsPagination,
    createSession,
    deleteSession,
    bulkDeleteSessions,
    renameSession,
    selectSession,
    clearDefaultSession,
  } = useSessionManager({ flowId: currentFlowId });

  const [openLogsModal, setOpenLogsModal] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  // True from the moment the sessions sidebar opens until its close animation
  // ends, so the list does not vanish while the column is still collapsing.
  const [sessionListShown, setSessionListShown] = useState(false);
  if (sidebarOpen && !sessionListShown) setSessionListShown(true);
  const [files, setFiles] = useState<FilePreviewType[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const panelRef = useRef<HTMLDivElement>(null);
  const logsModalTriggerRef = useRef<HTMLElement | null>(null);

  const { sendMessage } = useSendMessage({ sessionId: activeSessionId });
  const noInput = !hasChatInput;

  const { chatHistory } = useChatHistory(
    activeSessionId ?? currentFlowId ?? null,
  );

  useEffect(() => {
    if (chatHistory.length === 0 && !isBuilding && chatInputValue !== null) {
      setChatValueStore(chatInputValue);
    }
  }, [chatHistory.length, isBuilding, chatInputValue, setChatValueStore]);

  const stickyInstance = useStickToBottom({
    resize: "instant",
    initial: "instant",
  });

  // Scroll down only when a new message is appended (last-message id change);
  // prepending older history also grows the length and must not scroll.
  const prevLastMsgIdRef = useRef<string | undefined>(undefined);
  useEffect(() => {
    const lastMsg = chatHistory[chatHistory.length - 1];
    const lastId = lastMsg?.id;
    if (
      lastId &&
      prevLastMsgIdRef.current !== undefined &&
      lastId !== prevLastMsgIdRef.current &&
      shouldForceScrollOnNewMessage(lastMsg)
    ) {
      window.dispatchEvent(new Event("langflow-scroll-to-bottom"));
      stickyInstance.scrollToBottom("smooth");
    }
    prevLastMsgIdRef.current = lastId;
  }, [chatHistory, stickyInstance]);

  const { dragOver, dragEnter, dragLeave } = useDragAndDrop(
    setIsDragging,
    true,
  );

  const onDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);
  };

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      const outerDialog = panelRef.current?.closest('[role="dialog"]');
      const hasNestedOverlay = Array.from(
        document.querySelectorAll('[role="dialog"], [role="listbox"]'),
      ).some((el) => el !== outerDialog);
      if (hasNestedOverlay) return;
      if (e.target instanceof Node && !panelRef.current?.contains(e.target)) {
        return;
      }
      setOpen(false);
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [setOpen]);

  useEffect(() => {
    setSidebarOpen(isFullscreen);
  }, [isFullscreen]);

  useEffect(() => {
    if (!open) return;
    const raf = requestAnimationFrame(() => {
      const chatInput = panelRef.current?.querySelector<HTMLTextAreaElement>(
        '[data-testid="input-chat-playground"]',
      );
      (chatInput ?? panelRef.current)?.focus();
    });
    return () => cancelAnimationFrame(raf);
  }, [open]);

  const handleExitFullscreen = () => {
    setIsFullscreen(false);
    setOpen(true);
    setWidth(218);
  };

  const handleClose = () => {
    setOpen(false);
  };

  const handleEnterFullscreen = () => {
    setIsFullscreen(true);
  };

  // Stable so the memoized session rows it is passed to can skip re-renders.
  const handleOpenLogs = useCallback(
    (sessionId: string, triggerElement: HTMLElement | null) => {
      selectSession(sessionId);
      logsModalTriggerRef.current = triggerElement;
      setOpenLogsModal(true);
    },
    [selectSession],
  );

  return (
    <div
      ref={panelRef}
      tabIndex={-1}
      role="region"
      aria-label={t("misc.playground")}
      className="h-full w-full muted shadow-lg flex flex-col relative z-[50] @container/chat-panel"
      onDragOver={dragOver}
      onDragEnter={dragEnter}
      onDragLeave={dragLeave}
      onDrop={onDrop}
    >
      <div className="flex-1 flex overflow-hidden">
        <AnimatedConditional
          isOpen={sidebarOpen}
          width="236px"
          onAnimationComplete={() => setSessionListShown(sidebarOpen)}
        >
          <div className="h-full overflow-y-auto border-r border-border w-218 bg-primary-foreground">
            <div className="p-4">
              {/* This panel stays mounted while hidden; mounting one row per
                  session there is what froze the editor on large flows. */}
              {open && sessionListShown && (
                <ChatSidebar
                  sessions={sessions}
                  sessionsPagination={sessionsPagination}
                  onNewChat={createSession}
                  onSessionSelect={selectSession}
                  currentSessionId={activeSessionId}
                  onDeleteSession={deleteSession}
                  onOpenLogs={handleOpenLogs}
                  onRenameSession={renameSession}
                  onBulkDeleteSessions={bulkDeleteSessions}
                />
              )}
            </div>
          </div>
        </AnimatedConditional>
        {/* Chat and artifact panel sit side by side once the panel is wide
            enough and stack below ~860px. The artifact column only mounts
            while an artifact is open, so docked mode is untouched. */}
        <div className="flex flex-1 min-w-0 flex-col overflow-hidden @[860px]/chat-panel:flex-row">
          <div className="flex-1 flex flex-col min-w-0 overflow-hidden pt-2">
            <ChatHeader
              sessions={sessions}
              sessionsPagination={sessionsPagination}
              onNewChat={createSession}
              onSessionSelect={selectSession}
              currentSessionId={activeSessionId}
              currentFlowId={currentFlowId}
              onToggleFullscreen={
                isFullscreen ? handleExitFullscreen : handleEnterFullscreen
              }
              isFullscreen={isFullscreen}
              onDeleteSession={deleteSession}
              onClose={handleClose}
              openLogsModal={openLogsModal}
              setOpenLogsModal={setOpenLogsModal}
              logsModalTriggerRef={logsModalTriggerRef}
              onRenameSession={renameSession}
              onClearChat={clearDefaultSession}
            />
            <div className="flex-1 flex flex-col min-h-0 overflow-hidden playground-messages-wrapper">
              <StickToBottom
                instance={stickyInstance}
                className="flex-1 min-h-0 overflow-hidden"
              >
                <StickToBottom.Content className="flex flex-col min-h-full overflow-x-hidden ">
                  <div
                    className={`flex flex-col ${
                      isFullscreen && openArtifact === null
                        ? "w-full max-w-[744px] p-0 mx-auto"
                        : "w-full"
                    }`}
                  >
                    <Messages
                      visibleSession={activeSessionId ?? currentFlowId ?? null}
                      playgroundPage={true}
                    />
                  </div>
                </StickToBottom.Content>
                <SafariScrollFix />
              </StickToBottom>

              <div
                className={`flex-shrink-0 p-4 ${isFullscreen ? "flex justify-center" : ""}`}
              >
                <div
                  className={`${
                    isFullscreen && openArtifact === null
                      ? "w-full max-w-[744px]"
                      : "w-full"
                  } p-0`}
                >
                  <ChatInput
                    noInput={noInput}
                    playgroundPage={true}
                    files={files}
                    setFiles={setFiles}
                    isDragging={isDragging}
                    sendMessage={sendMessage}
                  />
                </div>
              </div>
            </div>
          </div>
          {openArtifact !== null && (
            <div className="flex min-h-0 min-w-0 flex-1 overflow-hidden">
              <PlaygroundArtifactPanel />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
