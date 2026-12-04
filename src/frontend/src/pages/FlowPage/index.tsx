import { useEffect, useState } from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { useTranslation } from "react-i18next";
import { useParams } from "react-router-dom";
import { AssistantPanel } from "@/components/core/assistantPanel";
import FlowHistoryRepairDialog from "@/components/core/flowHistoryRepairDialog";
import { FlowPageSlidingContainerContent } from "@/components/core/playgroundComponent/sliding-container/components/flow-page-sliding-container";
import { SidebarProvider, useSidebar } from "@/components/ui/sidebar";
import {
  SimpleSidebar,
  SimpleSidebarProvider,
} from "@/components/ui/simple-sidebar";
import { useRestoreCanvasHitl } from "@/controllers/API/agui/use-restore-canvas-hitl";
import { useGetFlow } from "@/controllers/API/queries/flows/use-get-flow";
import { useGetTypes } from "@/controllers/API/queries/flows/use-get-types";
import {
  ENABLE_NEW_SIDEBAR,
  ENABLE_TRIGGERS,
} from "@/customization/feature-flags";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import useSaveFlow from "@/hooks/flows/use-save-flow";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { useIsMobile } from "@/hooks/use-mobile";
import { useWebhookEvents } from "@/hooks/use-webhook-events";
import { SaveChangesModal } from "@/modals/saveChangesModal";
import useMultiplayerSession from "@/multiplayer/use-multiplayer-session";
import useAlertStore from "@/stores/alertStore";
import useAssistantManagerStore from "@/stores/assistantManagerStore";
import useFlowBuilderWelcomeStore from "@/stores/flowBuilderWelcomeStore";
import useFlowConflictStore from "@/stores/flowConflictStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { useShortcutsStore } from "@/stores/shortcuts";
import useTriggerEventsStore from "@/stores/triggerEventsStore";
import { useTypesStore } from "@/stores/typesStore";
import { uiLocale } from "@/utils/format-date";
import { customStringify } from "@/utils/reactflowUtils";
import { cn } from "@/utils/utils";
import useFlowStore from "../../stores/flowStore";
import useFlowsManagerStore from "../../stores/flowsManagerStore";
import AgentMainContent from "./components/AgentMainContent";
import {
  FlowSearchProvider,
  FlowSidebarComponent,
} from "./components/flowSidebarComponent";
import MemoriesMainContent from "./components/MemoriesMainContent";
import Page from "./components/PageComponent";
import { FlowInsightsContent } from "./components/TraceComponent/FlowInsightsContent";
import TriggerEventsMainContent from "./components/TriggerEventsMainContent";
import { useFlowLeaveBlocker } from "./hooks/use-flow-leave-blocker";
import useLoadFlowForRoute from "./hooks/use-load-flow-for-route";
import { useRunInspectionSync } from "./hooks/use-run-inspection-sync";
import { saveBeforeLeaving } from "./save-before-leaving";

function FlowPageMainContent({
  flowId,
  setIsLoading,
}: {
  flowId?: string;
  setIsLoading: (isLoading: boolean) => void;
}): JSX.Element {
  const { activeSection, setActiveSection, open, toggleSidebar } = useSidebar();
  const showTraces = ENABLE_NEW_SIDEBAR && activeSection === "traces";
  const showMemories = ENABLE_NEW_SIDEBAR && activeSection === "memories";
  const showEvents =
    ENABLE_NEW_SIDEBAR && ENABLE_TRIGGERS && activeSection === "events";
  const eventsRequested = useTriggerEventsStore((state) => state.openRequested);
  const clearEventsRequest = useTriggerEventsStore(
    (state) => state.clearOpenRequest,
  );

  // A node's "View events" opens this section, as its rail tab would.
  useEffect(() => {
    if (!eventsRequested) return;
    clearEventsRequest();
    setActiveSection("events");
    if (!open) toggleSidebar();
  }, [
    eventsRequested,
    clearEventsRequest,
    setActiveSection,
    open,
    toggleSidebar,
  ]);
  // The Agent tab is always available. It handles its own three states
  // (ineligible / eligible-not-serving / serving) inside AgentMainContent, so
  // there's nothing to fall back to the canvas for.
  const showAgent = ENABLE_NEW_SIDEBAR && activeSection === "agent";

  if (showAgent) {
    return <AgentMainContent />;
  }

  if (showTraces) {
    return (
      <div
        className="flex h-full w-full flex-col overflow-hidden"
        data-testid="flow-insights-embedded"
      >
        <FlowInsightsContent
          flowId={flowId}
          refreshOnMount
          showFlowActivityHeader
        />
      </div>
    );
  }

  if (showMemories) {
    return <MemoriesMainContent />;
  }

  if (showEvents) {
    return <TriggerEventsMainContent />;
  }

  return <Page setIsLoading={setIsLoading} />;
}

export default function FlowPage({ view }: { view?: boolean }): JSX.Element {
  const types = useTypesStore((state) => state.types);
  const { id } = useParams();

  useGetTypes({ flowId: id });

  const setCurrentFlow = useFlowsManagerStore((state) => state.setCurrentFlow);
  const currentFlow = useFlowStore((state) => state.currentFlow);
  const currentSavedFlow = useFlowsManagerStore((state) => state.currentFlow);
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const setNoticeData = useAlertStore((state) => state.setNoticeData);
  const { t } = useTranslation();
  const [isLoading, setIsLoading] = useState(false);

  useDocumentTitle(currentSavedFlow?.name);

  const changesNotSaved =
    customStringify(currentFlow) !== customStringify(currentSavedFlow) &&
    (currentFlow?.data?.nodes?.length ?? 0) > 0;

  const isBuilding = useFlowStore((state) => state.isBuilding);
  const blocker = useFlowLeaveBlocker(changesNotSaved || isBuilding);

  const setOnFlowPage = useFlowStore((state) => state.setOnFlowPage);
  const navigate = useCustomNavigate();
  const saveFlow = useSaveFlow();

  const flows = useFlowsManagerStore((state) => state.flows);
  const currentFlowId = useFlowsManagerStore((state) => state.currentFlowId);

  // Restore the Human Input awaiting-input badge after a reload (LE-1603 reconnect).
  useRestoreCanvasHitl(currentFlowId);
  // Run selection for the canvas run inspector, including `?run=` links.
  useRunInspectionSync(currentFlowId);

  const updatedAt = currentSavedFlow?.updated_at;
  const autoSaving = useFlowsManagerStore((state) => state.autoSaving);
  const stopBuilding = useFlowStore((state) => state.stopBuilding);

  const { mutateAsync: getFlow } = useGetFlow();
  const applyFlowToCanvas = useApplyFlowToCanvas();

  useLoadFlowForRoute({
    id,
    flows,
    currentFlowId,
    types,
    getFlow,
    applyFlowToCanvas,
    navigate,
  });

  // Connect to webhook events SSE for real-time feedback
  useWebhookEvents();

  // Send edits as operation batches and show other users' edits.
  useMultiplayerSession();

  const handleSave = () => {
    // Leaving during a conflict is a discard: the save on the way out cannot
    // succeed and the blocker's autosave branch proceeds regardless.
    const conflictState = useFlowConflictStore.getState();
    if (conflictState.conflict?.flowId === currentFlowId) {
      // Stay on the flow so the unsaved work is not walked away from, but do not
      // raise the dialog: navigating is not a request to open one. The banner is
      // there, and clicking it is how the person asks.
      blocker.reset?.();
      setNoticeData({ title: t("multiEdit.notice.resolveBeforeSaving") });
      return;
    }
    void saveBeforeLeaving({
      saveFlow,
      autoSaving,
      proceed: () => blocker.proceed?.(),
      reset: () => blocker.reset?.(),
      onSaved: () => {
        setSuccessData({
          title: t("flow.savedSuccessfully"),
        });
      },
    });
  };

  const handleExit = () => {
    if (isBuilding) {
      // Do nothing, let the blocker handle it
    } else if (changesNotSaved) {
      if (blocker.proceed) blocker.proceed();
    } else {
      navigate("/all");
    }
  };

  useEffect(() => {
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      if (changesNotSaved || isBuilding) {
        event.preventDefault();
        event.returnValue = ""; // Required for Chrome
      }
    };

    window.addEventListener("beforeunload", handleBeforeUnload);

    return () => {
      window.removeEventListener("beforeunload", handleBeforeUnload);
    };
  }, [changesNotSaved, isBuilding]);

  useEffect(() => {
    setOnFlowPage(true);

    return () => {
      setOnFlowPage(false);
      setCurrentFlow(undefined);
      // Reset playground state when leaving the flow
      setSlidingContainerOpen(false);
      setIsFullscreen(false);
    };
  }, [id]);

  useEffect(() => {
    if (
      blocker.state === "blocked" &&
      autoSaving &&
      changesNotSaved &&
      !isBuilding
    ) {
      handleSave();
    }
  }, [blocker.state, isBuilding]);

  useEffect(() => {
    if (blocker.state === "blocked") {
      if (isBuilding) {
        stopBuilding();
      } else if (!changesNotSaved) {
        blocker.proceed && blocker.proceed();
      }
    }
  }, [blocker.state, isBuilding]);

  const isMobile = useIsMobile();
  // When the welcome overlay is open, the FlowSidebarComponent should be
  // completely hidden — the welcome paints its own faux rail and any flash
  // of the real expanded sidebar is jarring on first paint.
  const isWelcomeOpen = useFlowBuilderWelcomeStore((state) => state.isOpen);
  const isSlidingContainerOpen = usePlaygroundStore((state) => state.isOpen);
  const setSlidingContainerOpen = usePlaygroundStore(
    (state) => state.setIsOpen,
  );
  const isFullscreen = usePlaygroundStore((state) => state.isFullscreen);
  const setIsFullscreen = usePlaygroundStore((state) => state.setIsFullscreen);
  const inputs = useFlowStore((state) => state.inputs);
  const outputs = useFlowStore((state) => state.outputs);

  // Assistant state
  const assistantOpen = useAssistantManagerStore(
    (state) => state.assistantSidebarOpen,
  );
  const setAssistantOpen = useAssistantManagerStore(
    (state) => state.setAssistantSidebarOpen,
  );

  // Toggle assistant with configurable shortcut (only when not typing in an input)
  const aiAssistantShortcut = useShortcutsStore((state) => state.aiAssistant);
  useHotkeys(
    aiAssistantShortcut,
    () => setAssistantOpen(!assistantOpen),
    {
      preventDefault: true,
      enableOnFormTags: false,
    },
    [assistantOpen, aiAssistantShortcut],
  );

  // Close assistant with Escape
  useHotkeys(
    "escape",
    () => {
      if (assistantOpen) setAssistantOpen(false);
    },
    {
      enableOnFormTags: true,
    },
    [assistantOpen],
  );

  // Auto-close playground when all chat components are removed
  useEffect(() => {
    const hasChatInput = inputs.some((input) => input.type === "ChatInput");
    const hasChatOutput = outputs.some(
      (output) => output.type === "ChatOutput",
    );

    if (isSlidingContainerOpen && !hasChatInput && !hasChatOutput) {
      setSlidingContainerOpen(false);
      setIsFullscreen(false);
    }
  }, [
    inputs,
    outputs,
    isSlidingContainerOpen,
    setSlidingContainerOpen,
    setIsFullscreen,
  ]);

  return (
    <>
      <div className="flow-page-positioning">
        {currentFlow && (
          <div className="flex h-full overflow-hidden">
            {/* Main content + Playground Sidebar (right) */}
            <SimpleSidebarProvider
              width="326px"
              minWidth={0.15}
              maxWidth={0.6}
              open={isSlidingContainerOpen}
              onOpenChange={(open) => {
                const wasOpen = isSlidingContainerOpen;
                setSlidingContainerOpen(open);
                if (open && !wasOpen) {
                  setIsFullscreen(true);
                }
              }}
              fullscreen={isFullscreen}
              onMaxWidth={() => {
                setIsFullscreen(true);
                setSlidingContainerOpen(true);
              }}
            >
              <div
                className="contents"
                inert={isSlidingContainerOpen && isFullscreen}
                aria-hidden={isSlidingContainerOpen && isFullscreen}
              >
                <SidebarProvider
                  width="17.5rem"
                  defaultOpen={!isMobile}
                  segmentedSidebar={ENABLE_NEW_SIDEBAR}
                >
                  {/* Assistant Panel — single instance, mounted INSIDE the
                    SidebarProvider so it can read sidebar open state via
                    ``useSidebar`` and shift its horizontal position when the
                    sidebar slides off-canvas. */}
                  <AssistantPanel
                    isOpen={assistantOpen}
                    onClose={() => setAssistantOpen(false)}
                  />
                  <FlowSearchProvider>
                    {/* FlowSidebarComponent - stays in place. Wrapped in a
                      ``display: none`` container while the welcome is open
                      so it never paints on first render (and never flashes
                      while the welcome's open-effect catches up). The
                      wrapper uses ``display: contents`` when visible so it
                      doesn't break the parent flex layout. */}
                    {!view && (
                      <div
                        style={{
                          display: isWelcomeOpen ? "none" : "contents",
                        }}
                      >
                        <FlowSidebarComponent isLoading={isLoading} />
                      </div>
                    )}

                    <main
                      className={cn(
                        "flex flex-1 min-w-0 overflow-hidden transition-all duration-300",
                        isSlidingContainerOpen &&
                          !isFullscreen &&
                          "rounded-xl m-2 mr-0",
                      )}
                    >
                      <div className="h-full w-full">
                        <FlowPageMainContent
                          flowId={id}
                          setIsLoading={setIsLoading}
                        />
                      </div>
                    </main>
                  </FlowSearchProvider>
                </SidebarProvider>
              </div>
              <SimpleSidebar resizable={!isFullscreen} className="h-full">
                <FlowPageSlidingContainerContent
                  isFullscreen={isFullscreen}
                  setIsFullscreen={setIsFullscreen}
                />
              </SimpleSidebar>
            </SimpleSidebarProvider>
          </div>
        )}
      </div>
      {blocker.state === "blocked" && (
        <>
          {!isBuilding && currentSavedFlow && (
            <SaveChangesModal
              onSave={handleSave}
              onCancel={() => blocker.reset?.()}
              onProceed={handleExit}
              flowName={currentSavedFlow.name}
              lastSaved={
                updatedAt
                  ? new Date(updatedAt).toLocaleString(uiLocale(), {
                      hour: "numeric",
                      minute: "numeric",
                      second: "numeric",
                      month: "numeric",
                      day: "numeric",
                    })
                  : undefined
              }
              autoSave={autoSaving}
            />
          )}
        </>
      )}
      <FlowHistoryRepairDialog />
    </>
  );
}
