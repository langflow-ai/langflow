import { act, fireEvent, render, screen } from "@testing-library/react";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { PlaygroundArtifactContent } from "@/types/chat";
import { FlowPageSlidingContainerContent } from "../flow-page-sliding-container";

jest.mock("use-stick-to-bottom", () => {
  const StickToBottom = ({ children }: { children?: React.ReactNode }) => (
    <>{children}</>
  );
  StickToBottom.Content = ({ children }: { children?: React.ReactNode }) => (
    <>{children}</>
  );
  return {
    StickToBottom,
    useStickToBottom: () => ({ scrollToBottom: jest.fn() }),
  };
});

// The artifact panel pulls in the syntax highlighter, which this suite has no
// reason to load; its own suite covers it.
jest.mock(
  "@/components/core/chatComponents/artifact/playground-artifact-panel",
  () => ({
    PlaygroundArtifactPanel: () => (
      <div data-testid="playground-artifact-panel" />
    ),
  }),
);

jest.mock("@/components/common/safari-scroll-fix", () => ({
  SafariScrollFix: ({ children }: { children?: React.ReactNode }) => (
    <>{children}</>
  ),
}));

jest.mock(
  "@/components/core/playgroundComponent/chat-view/chat-header/components/chat-header",
  () => ({
    ChatHeader: () => <div data-testid="chat-header" />,
  }),
);

jest.mock(
  "@/components/core/playgroundComponent/chat-view/chat-header/components/chat-sidebar",
  () => ({
    ChatSidebar: () => <div data-testid="chat-sidebar" />,
  }),
);

jest.mock(
  "@/components/core/playgroundComponent/chat-view/hooks/use-send-message",
  () => ({
    useSendMessage: () => ({ sendMessage: jest.fn() }),
  }),
);

jest.mock(
  "@/components/core/playgroundComponent/hooks/use-get-flow-id",
  () => ({
    useGetFlowId: () => "flow-1",
  }),
);

// Pressing "finish animation" stands in for framer-motion ending a width
// animation.
jest.mock("@/components/ui/animated-close", () => ({
  AnimatedConditional: ({
    children,
    onAnimationComplete,
  }: {
    children?: React.ReactNode;
    onAnimationComplete?: () => void;
  }) => (
    <>
      {onAnimationComplete && (
        <button type="button" onClick={onAnimationComplete}>
          finish animation
        </button>
      )}
      {children}
    </>
  ),
}));

const mockSetOpen = jest.fn();
let mockPanelOpen = true;
jest.mock("@/components/ui/simple-sidebar", () => ({
  useSimpleSidebar: () => ({
    open: mockPanelOpen,
    setOpen: mockSetOpen,
    setWidth: jest.fn(),
  }),
}));

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector: (state: Record<string, unknown>) => unknown) =>
    selector({
      inputs: [],
      nodes: [],
      isBuilding: false,
    }),
}));

jest.mock("@/stores/utilityStore", () => ({
  useUtilityStore: (selector: (state: Record<string, unknown>) => unknown) =>
    selector({ setChatValueStore: jest.fn() }),
}));

jest.mock("../../../chat-view/chat-input", () => ({
  ChatInput: () => <textarea data-testid="input-chat-playground" />,
}));

jest.mock("../../../chat-view/chat-input/hooks/use-drag-and-drop", () => ({
  __esModule: true,
  default: () => ({
    dragOver: jest.fn(),
    dragEnter: jest.fn(),
    dragLeave: jest.fn(),
  }),
}));

jest.mock("../../../chat-view/chat-messages", () => ({
  Messages: () => <div data-testid="messages" />,
}));

jest.mock("../../../chat-view/chat-messages/hooks/use-chat-history", () => ({
  useChatHistory: () => ({ chatHistory: [] }),
}));

jest.mock("../../../hooks/use-session-manager", () => ({
  useSessionManager: () => ({
    activeSessionId: "session-1",
    sessions: ["session-1"],
    createSession: jest.fn(),
    deleteSession: jest.fn(),
    bulkDeleteSessions: jest.fn(),
    renameSession: jest.fn(),
    selectSession: jest.fn(),
    clearDefaultSession: jest.fn(),
  }),
}));

const noop = () => {};

const renderPanel = () =>
  render(
    <FlowPageSlidingContainerContent isFullscreen setIsFullscreen={noop} />,
  );

describe("FlowPageSlidingContainerContent — Escape handling (WCAG 2.1.2)", () => {
  afterEach(() => {
    mockSetOpen.mockClear();
    document
      .querySelectorAll("[data-testid='fake-overlay']")
      .forEach((el) => el.remove());
  });

  it("closes the panel on Escape when nothing nested is open", () => {
    renderPanel();

    // Dispatch on a real element inside the panel (not `document` itself)
    // so `event.target` reflects where a real keypress would originate —
    // matching the panelRef-containment check the handler relies on.
    fireEvent.keyDown(screen.getByTestId("chat-header"), { key: "Escape" });

    expect(mockSetOpen).toHaveBeenCalledWith(false);
  });

  // Regression guard: this raw document-level listener used to close the
  // whole Playground panel on ANY Escape press, including ones meant for a
  // nested overlay (the Session logs modal, or the session row's "More
  // options" dropdown). Those overlays keep DOM focus on their own trigger
  // — which sits inside this panel — for as long as they're open, so
  // checking event.target's position alone can't tell "a dropdown is open,
  // let it self-close" apart from "nothing nested is open, close the
  // panel." The fix also checks for the overlay's own presence in the DOM.
  it("does not close the panel on Escape when a nested dialog is present, even if the keypress bubbles from inside the panel", () => {
    renderPanel();

    const overlay = document.createElement("div");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("data-testid", "fake-overlay");
    document.body.appendChild(overlay);

    // Some overlays (e.g. the "More options" dropdown) keep DOM focus on
    // their trigger — which sits inside the panel — while open, so this
    // must be blocked purely by the overlay's presence, not by target
    // position. Dispatch from inside the panel to prove that.
    fireEvent.keyDown(screen.getByTestId("chat-header"), { key: "Escape" });

    expect(mockSetOpen).not.toHaveBeenCalled();
  });

  it("does not close the panel on Escape when a nested listbox is present", () => {
    renderPanel();

    const overlay = document.createElement("div");
    overlay.setAttribute("role", "listbox");
    overlay.setAttribute("data-testid", "fake-overlay");
    document.body.appendChild(overlay);

    fireEvent.keyDown(overlay, { key: "Escape" });

    expect(mockSetOpen).not.toHaveBeenCalled();
  });

  it("still closes the panel on Escape from inside it, once a nested overlay has been removed", () => {
    renderPanel();

    const overlay = document.createElement("div");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("data-testid", "fake-overlay");
    document.body.appendChild(overlay);
    overlay.remove();

    fireEvent.keyDown(screen.getByTestId("chat-header"), { key: "Escape" });

    expect(mockSetOpen).toHaveBeenCalledWith(false);
  });

  it("ignores non-Escape keys", () => {
    renderPanel();

    fireEvent.keyDown(screen.getByTestId("chat-header"), { key: "a" });

    expect(mockSetOpen).not.toHaveBeenCalled();
  });
});

describe("FlowPageSlidingContainerContent — session list mounting", () => {
  afterEach(() => {
    mockPanelOpen = true;
  });

  // The panel stays mounted while hidden; rendering a row per session there
  // froze the editor on flows with thousands of sessions.
  it("does not mount the session list while the panel is closed", () => {
    mockPanelOpen = false;

    renderPanel();

    expect(screen.queryByTestId("chat-sidebar")).not.toBeInTheDocument();
  });

  it("mounts the session list once the panel is open", () => {
    renderPanel();

    expect(screen.getByTestId("chat-sidebar")).toBeInTheDocument();
  });

  it("keeps the session list until the sidebar has finished collapsing", () => {
    const { rerender } = renderPanel();

    rerender(
      <FlowPageSlidingContainerContent
        isFullscreen={false}
        setIsFullscreen={noop}
      />,
    );
    expect(screen.getByTestId("chat-sidebar")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "finish animation" }));
    expect(screen.queryByTestId("chat-sidebar")).not.toBeInTheDocument();
  });
});

describe("FlowPageSlidingContainerContent — artifact split", () => {
  const artifact: PlaygroundArtifactContent = {
    type: "artifact",
    artifact_id: "art-1",
    artifact_key: "sales-report",
    version: 1,
    kind: "html",
    title: "Sales report",
    size_bytes: 10,
  };

  afterEach(() =>
    act(() => {
      usePlaygroundStore.getState().closeArtifact();
    }),
  );

  it("does not mount the panel while no artifact is open", () => {
    renderPanel();

    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();
    // Docked / fullscreen reading width is unchanged.
    expect(screen.getByTestId("messages").parentElement?.className).toContain(
      "max-w-[744px]",
    );
  });

  it("mounts the panel and drops the reading-width cap once an artifact opens", () => {
    usePlaygroundStore.getState().setOpenArtifact(artifact);

    renderPanel();

    expect(screen.getByTestId("playground-artifact-panel")).toBeInTheDocument();
    expect(
      screen.getByTestId("messages").parentElement?.className,
    ).not.toContain("max-w-[744px]");
  });

  it("gives the artifact column an equal share of the row", () => {
    usePlaygroundStore.getState().setOpenArtifact(artifact);

    renderPanel();

    const column = screen.getByTestId(
      "playground-artifact-panel",
    ).parentElement;
    const chatColumn = column?.previousElementSibling;
    expect(column?.className).toContain("flex-1");
    expect(column?.className).toContain("min-w-0");
    // Same growth as the chat column: neither starves the other.
    expect(chatColumn?.className).toContain("flex-1");
    expect(chatColumn?.className).toContain("min-w-0");
  });

  it("stacks the two columns below the container-query breakpoint", () => {
    usePlaygroundStore.getState().setOpenArtifact(artifact);

    renderPanel();

    const split = screen.getByTestId("playground-artifact-panel").parentElement
      ?.parentElement;
    expect(split?.className).toContain("flex-col");
    expect(split?.className).toContain("@[860px]/chat-panel:flex-row");
    expect(split?.className).toContain("min-w-0");
  });
});
