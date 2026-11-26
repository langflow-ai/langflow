import { useTranslation } from "react-i18next";

const ROLES = ["human", "ai", "system", "tool", "function", "chat"];

type MessageRow = {
  type: string;
  data: {
    content: unknown;
    role?: string;
    tool_calls?: { name: string; args: unknown }[];
  };
};

const isToolCall = (call: unknown) =>
  typeof (call as { name?: unknown } | null)?.name === "string";

/**
 * Rows from `messages_to_table`: a message type and its complete record, nothing else. Any other
 * table, a near miss included, gets the plain grid instead of a view that cannot render it.
 */
export function asMessageRows(rows: unknown): MessageRow[] | null {
  return Array.isArray(rows) &&
    rows.length > 0 &&
    rows.every(
      (row) =>
        Object.keys(row ?? {}).length === 2 &&
        ROLES.includes(row.type) &&
        typeof row.data === "object" &&
        row.data !== null &&
        "content" in row.data &&
        (row.data.role == null || typeof row.data.role === "string") &&
        (row.data.tool_calls == null ||
          (Array.isArray(row.data.tool_calls) &&
            row.data.tool_calls.every(isToolCall))),
    )
    ? rows
    : null;
}

// LangChain content is a string or a list of blocks; non-text blocks show their type.
function contentText(content: unknown): string {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .map((block) =>
      typeof block === "string"
        ? block
        : typeof block?.text === "string"
          ? block.text
          : `[${block?.type}]`,
    )
    .join("\n");
}

export default function MessageTableView({ rows }: { rows: MessageRow[] }) {
  const { t } = useTranslation();
  return (
    <ol className="divide-y divide-border rounded-md border border-border">
      {rows.map((row, index) => {
        const text = contentText(row.data.content);
        return (
          <li key={index} className="space-y-1 p-3">
            <p className="text-xs font-medium text-muted-foreground">
              {row.type === "chat"
                ? row.data.role
                : t(`output.messageRole.${row.type}`)}
            </p>
            {text && (
              <p className="whitespace-pre-wrap break-words text-sm">{text}</p>
            )}
            {row.data.tool_calls?.map((call, callIndex) => (
              <p key={callIndex} className="break-all font-mono text-xs">
                {call.name}({JSON.stringify(call.args)})
              </p>
            ))}
          </li>
        );
      })}
    </ol>
  );
}
