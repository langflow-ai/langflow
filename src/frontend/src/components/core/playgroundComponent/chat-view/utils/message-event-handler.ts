import { useMessagesStore } from "@/stores/messagesStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { type ContentBlockItem, isGroupedBlock } from "@/types/chat";
import type { Message } from "@/types/messages";
import { removeMessages, updateMessage } from "./message-utils";

/**
 * Records the artifacts this message carries as streamed, so the transcript
 * can open the panel for them. A build stream is the only place that can tell
 * a newly produced artifact from one read back out of stored history, which
 * looks identical by the time it reaches a card.
 */
const markStreamedArtifacts = (
  blocks: ContentBlockItem[] | null | undefined,
): void => {
  for (const block of blocks ?? []) {
    if (isGroupedBlock(block)) {
      markStreamedArtifacts(block.contents);
      continue;
    }
    if (block.type === "artifact") {
      usePlaygroundStore
        .getState()
        .markArtifactStreamed(block.artifact_id, block.version);
    }
  }
};

/**
 * Handles message-related events from the build process.
 * Updates both React Query cache (used by the internal playground)
 * and useMessagesStore (used by the shareable playground / IOModal).
 */
export const handleMessageEvent = (
  eventType: string,
  data: unknown,
): boolean => {
  switch (eventType) {
    case "add_message": {
      markStreamedArtifacts((data as Message).content_blocks);
      // Update React Query cache (internal playground)
      updateMessage(data as Message);
      // Update Zustand store (shareable playground / IOModal)
      useMessagesStore.getState().addMessage(data as Message);
      return true;
    }
    case "token": {
      const d = data as Record<string, unknown>;
      const tokenMessage = {
        id: d.id,
        flow_id: d.flow_id || "",
        session_id: d.session_id || "",
        text: d.chunk || "",
        sender: d.sender || "Machine",
        sender_name: d.sender_name || "AI",
        timestamp: d.timestamp || new Date().toISOString(),
        files: d.files || [],
        edit: d.edit || false,
        background_color: d.background_color || "",
        text_color: d.text_color || "",
        properties: { ...(d.properties as object), state: "partial" },
      } as Message;
      // Update React Query cache (internal playground)
      updateMessage(tokenMessage);
      // Update Zustand store (shareable playground / IOModal)
      useMessagesStore.getState().addMessage(tokenMessage);
      return true;
    }
    case "remove_message": {
      const rm = data as Record<string, string>;
      // Remove from React Query cache
      removeMessages([rm.id], rm.session_id || "", rm.flow_id || "");
      // Remove from Zustand store
      useMessagesStore.getState().removeMessage(data as Message);
      return true;
    }
    case "error": {
      if ((data as Record<string, unknown>)?.category === "error") {
        // Update React Query cache
        updateMessage(data as Message);
        // Update Zustand store
        useMessagesStore.getState().addMessage(data as Message);
      }
      return true;
    }
    default:
      // Not a message event, return false to indicate it wasn't handled
      return false;
  }
};
