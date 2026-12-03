import { usePlaygroundStore } from "@/stores/playgroundStore";
import type { ContentBlockItem } from "@/types/chat";
import type { Message } from "@/types/messages";
import { handleMessageEvent } from "../message-event-handler";

/**
 * The build stream is the only place that knows an artifact is new rather than
 * read back from stored history, so `add_message` records what it carries.
 */

jest.mock("../message-utils", () => ({
  updateMessage: jest.fn(),
  removeMessages: jest.fn(),
}));
const addMessage = jest.fn();
const removeMessage = jest.fn();
jest.mock("@/stores/messagesStore", () => ({
  useMessagesStore: {
    getState: () => ({ addMessage, removeMessage }),
  },
}));

const artifactBlock = (
  artifactId: string,
  version: number,
): ContentBlockItem => ({
  type: "artifact",
  artifact_id: artifactId,
  artifact_key: artifactId,
  version,
  kind: "html",
  title: "Sales report",
  size_bytes: 12,
});

const message = (blocks: ContentBlockItem[]): Message =>
  ({
    id: "msg-1",
    flow_id: "flow-1",
    session_id: "session-1",
    sender: "Machine",
    sender_name: "AI",
    text: "here you go",
    content_blocks: blocks,
  }) as Message;

const claim = (artifactId: string, version: number) =>
  usePlaygroundStore.getState().claimStreamedArtifact(artifactId, version);

describe("handleMessageEvent", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    usePlaygroundStore.getState().reset();
  });

  it("records an artifact an added message carries, nested group included", () => {
    handleMessageEvent(
      "add_message",
      message([
        artifactBlock("art-1", 2),
        {
          type: "group",
          title: "Artifacts",
          contents: [artifactBlock("art-2", 1)],
        } as ContentBlockItem,
      ]),
    );

    expect(claim("art-1", 2)).toBe(true);
    expect(claim("art-2", 1)).toBe(true);
  });

  it("records nothing for a version the message does not carry", () => {
    handleMessageEvent("add_message", message([artifactBlock("art-1", 2)]));

    expect(claim("art-1", 3)).toBe(false);
  });

  it("records nothing for a referenced artifact that has no id yet", () => {
    // The producing tool emits the reference before the artifact is written.
    handleMessageEvent("add_message", message([artifactBlock("", 1)]));

    expect(usePlaygroundStore.getState().streamedArtifacts.size).toBe(0);
  });

  it("records nothing when a message is removed", () => {
    handleMessageEvent(
      "remove_message",
      message([artifactBlock("art-1", 2)]) as unknown as Message,
    );

    expect(claim("art-1", 2)).toBe(false);
    expect(removeMessage).toHaveBeenCalled();
  });

  it("appends a streamed token to the message as a partial", () => {
    expect(handleMessageEvent("token", { id: "msg-1", chunk: "hel" })).toBe(
      true,
    );

    expect(addMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        id: "msg-1",
        text: "hel",
        properties: expect.objectContaining({ state: "partial" }),
      }),
    );
  });

  it("stores an error event only when it is categorised as one", () => {
    expect(handleMessageEvent("error", { id: "msg-1", category: "info" })).toBe(
      true,
    );
    expect(addMessage).not.toHaveBeenCalled();

    handleMessageEvent("error", { id: "msg-1", category: "error" });

    expect(addMessage).toHaveBeenCalledTimes(1);
  });

  it("leaves an event it does not own to the next handler", () => {
    expect(handleMessageEvent("build_end", { id: "msg-1" })).toBe(false);
    expect(addMessage).not.toHaveBeenCalled();
  });
});
