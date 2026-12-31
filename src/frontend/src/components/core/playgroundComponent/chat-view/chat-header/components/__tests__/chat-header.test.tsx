import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { ChatHeader } from "../chat-header";

jest.mock("@/components/ui/animated-close", () => ({
  AnimatedConditional: ({ children }: { children: ReactNode }) => (
    <>{children}</>
  ),
}));

jest.mock("../chat-sessions-dropdown", () => ({
  ChatSessionsDropdown: ({
    showApiSessions = false,
    onShowApiSessionsChange,
  }: {
    showApiSessions?: boolean;
    onShowApiSessionsChange?: (show: boolean) => void;
  }) => (
    <button
      type="button"
      data-testid="fullscreen-session-dropdown"
      data-show-api-sessions={String(showApiSessions)}
      onClick={() => onShowApiSessionsChange?.(!showApiSessions)}
    >
      sessions
    </button>
  ),
}));

jest.mock("../chat-header-actions", () => ({
  ChatHeaderActions: () => <div data-testid="chat-header-actions" />,
}));
jest.mock("../chat-header-title", () => ({
  ChatHeaderTitle: () => <div data-testid="chat-header-title" />,
}));
jest.mock("../session-logs-modal", () => ({
  SessionLogsModal: () => null,
}));
jest.mock("../session-more-menu", () => ({
  SessionMoreMenu: () => null,
}));
jest.mock("../../hooks/use-rename-session", () => ({
  useRenameSession: () => ({
    isEditing: false,
    handleEditStart: jest.fn(),
    handleEditCancel: jest.fn(),
    handleEditSave: jest.fn(),
  }),
}));
jest.mock("../../hooks/use-session-has-messages", () => ({
  useSessionHasMessages: () => false,
}));
jest.mock("../../hooks/use-session-more-menu-handlers", () => ({
  useSessionMoreMenuHandlers: () => ({ onMessageLogs: jest.fn() }),
}));
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: { setSuccessData: jest.Mock }) => unknown) =>
    selector({ setSuccessData: jest.fn() }),
}));

const sessionsPagination = {
  hasNextPage: false,
  isFetchingNextPage: false,
  fetchNextPage: jest.fn(),
};

describe("ChatHeader", () => {
  it("keeps the API-session control available in fullscreen", () => {
    const onShowApiSessionsChange = jest.fn();

    render(
      <ChatHeader
        sessions={["flow-1"]}
        sessionsPagination={sessionsPagination}
        currentSessionId="flow-1"
        currentFlowId="flow-1"
        isFullscreen
        onShowApiSessionsChange={onShowApiSessionsChange}
      />,
    );

    const dropdown = screen.getByTestId("fullscreen-session-dropdown");
    expect(dropdown).toHaveAttribute("data-show-api-sessions", "false");

    fireEvent.click(dropdown);

    expect(onShowApiSessionsChange).toHaveBeenCalledWith(true);
  });
});
