import { useTranslation } from "react-i18next";
import { SanitizedMarkdown } from "@/components/core/sanitizedMarkdown";

type MarkdownFieldProps = {
  chat: {
    stream_url?: string | null;
    properties?: Record<string, unknown>;
  };
  isEmpty: boolean;
  chatMessage: string;
  editedFlag: React.ReactNode;
  isAudioMessage?: boolean;
};

export const MarkdownField = ({
  chat,
  isEmpty,
  chatMessage,
  editedFlag,
  isAudioMessage,
}: MarkdownFieldProps) => {
  const { t } = useTranslation();

  // Opt-out flag: a flow that wants its source printed sets `render_documents`
  // false on the Chat Output. Missing means render — voice messages, and
  // history written before the flag existed, carry no such property and must
  // not regress to code blocks.
  const renderDocuments = chat.properties?.render_documents !== false;

  return (
    <div className="w-full items-baseline gap-2">
      <SanitizedMarkdown
        chatMessage={chatMessage}
        isEmpty={isEmpty}
        renderDocuments={renderDocuments}
        emptyMessage={
          isEmpty && !chat.stream_url
            ? t("chat.emptyOutputSendMessage")
            : undefined
        }
      />
      {editedFlag}
    </div>
  );
};
