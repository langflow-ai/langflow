import { act, fireEvent, render, screen } from "@testing-library/react";
import { createRunJsonPreviews } from "@/controllers/API/agui/json-previews";
import useFlowStore from "@/stores/flowStore";
import type { ChatMessageType } from "@/types/chat";
import { BotMessage } from "../bot-message";

jest.mock("@/assets/LangflowLogo.svg?react", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("@/components/core/chatComponents/ContentBlockDisplay", () => ({
  ContentBlockDisplay: () => null,
}));

const mockUpdateMessage = jest.fn();

jest.mock("@/controllers/API/queries/messages", () => ({
  useUpdateMessage: () => ({ mutate: mockUpdateMessage }),
}));

jest.mock("../message-options", () => ({
  EditMessageButton: ({
    onCopy,
    onEvaluate,
  }: {
    onCopy: () => void;
    onEvaluate: (value: boolean) => void;
  }) => (
    <div>
      <button type="button" data-testid="copy" onClick={onCopy} />
      <button
        type="button"
        data-testid="like"
        onClick={() => onEvaluate(true)}
      />
    </div>
  ),
}));

jest.mock("@/customization/components/custom-markdown-field", () => ({
  CustomMarkdownField: ({ chatMessage }: { chatMessage: string }) => (
    <div data-testid="markdown-field">{chatMessage}</div>
  ),
}));

const RAW_TEXT = '{"items": [1, 2, "par';
const PREVIEW = '{\n  "items": [\n    1,\n    2,\n    "par"\n  ]\n}';

const streamingChat = (
  overrides: Partial<ChatMessageType> = {},
): ChatMessageType => ({
  id: "message-1",
  message: RAW_TEXT,
  isSend: false,
  sender_name: "AI",
  timestamp: "2024-01-01T10:00:00Z",
  session: "session-1",
  files: [],
  content_blocks: [],
  category: "message",
  properties: { state: "partial" },
  ...overrides,
});

const renderBotMessage = (
  chat: ChatMessageType,
  { lastMessage = true }: { lastMessage?: boolean } = {},
) =>
  render(
    <BotMessage
      chat={chat}
      lastMessage={lastMessage}
      updateChat={jest.fn()}
      closeChat={jest.fn()}
      playgroundPage={false}
    />,
  );

const previews = createRunJsonPreviews();

beforeEach(() => {
  jest.clearAllMocks();
  useFlowStore.setState({ isBuilding: true });
  previews.update("token", { id: "message-1", json_preview: PREVIEW });
  Object.assign(navigator, { clipboard: { writeText: jest.fn() } });
});

afterEach(() => previews.clear());

describe("BotMessage JSON preview", () => {
  it("shows the preview as preformatted text instead of the raw stream while streaming", () => {
    renderBotMessage(streamingChat());

    const preview = screen.getByTestId("json-preview");
    expect(preview.tagName).toBe("PRE");
    expect(preview.textContent).toBe(PREVIEW);
    expect(screen.queryByTestId("markdown-field")).not.toBeInTheDocument();
  });

  it("renders preview content as escaped text, never as markup", () => {
    const hostile =
      '{\n  "html": "<img src=x onerror=alert(1)> <b>bold</b>"\n}';

    previews.update("token", { id: "message-1", json_preview: hostile });
    renderBotMessage(streamingChat());

    const preview = screen.getByTestId("json-preview");
    expect(preview.textContent).toBe(hostile);
    expect(preview.querySelector("img")).toBeNull();
    expect(preview.querySelector("b")).toBeNull();
  });

  it("shows the raw text once the build is no longer running, as after a cancel", () => {
    renderBotMessage(streamingChat());
    act(() => useFlowStore.setState({ isBuilding: false }));

    expect(screen.queryByTestId("json-preview")).not.toBeInTheDocument();
    expect(screen.getByTestId("markdown-field").textContent).toBe(RAW_TEXT);
  });

  it("shows the raw text of a completed message even if a preview is still attached", () => {
    renderBotMessage(streamingChat({ properties: { state: "complete" } }));

    expect(screen.queryByTestId("json-preview")).not.toBeInTheDocument();
    expect(screen.getByTestId("markdown-field").textContent).toBe(RAW_TEXT);
  });

  it("shows the raw text of a message that is not the one being built", () => {
    renderBotMessage(streamingChat(), { lastMessage: false });

    expect(screen.queryByTestId("json-preview")).not.toBeInTheDocument();
    expect(screen.getByTestId("markdown-field").textContent).toBe(RAW_TEXT);
  });

  it("shows the raw stream when the message has no preview", () => {
    renderBotMessage(streamingChat({ id: "message-2" }));

    expect(screen.queryByTestId("json-preview")).not.toBeInTheDocument();
    expect(screen.getByTestId("markdown-field").textContent).toBe(RAW_TEXT);
  });

  it("keeps the latest preview until an explicit clear", () => {
    renderBotMessage(streamingChat());
    act(() => {
      previews.update("token", { id: "message-1", chunk: "tial" });
      previews.update("add_message", {
        id: "message-1",
        properties: { state: "partial" },
      });
    });
    expect(screen.getByTestId("json-preview").textContent).toBe(PREVIEW);
    act(() => previews.update("token", { id: "message-1", json_preview: "" }));
    expect(screen.getByTestId("markdown-field").textContent).toBe(RAW_TEXT);
  });

  it("copies the raw text, not the preview", () => {
    renderBotMessage(streamingChat());

    fireEvent.click(screen.getByTestId("copy"));

    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(RAW_TEXT);
  });

  it("sends the raw text and no preview when the answer is evaluated", () => {
    renderBotMessage(streamingChat());

    fireEvent.click(screen.getByTestId("like"));

    const [{ message }] = mockUpdateMessage.mock.calls[0];
    expect(message.text).toBe(RAW_TEXT);
    expect(message.properties.positive_feedback).toBe(true);
    expect(message).not.toHaveProperty("json_preview");
  });
});
