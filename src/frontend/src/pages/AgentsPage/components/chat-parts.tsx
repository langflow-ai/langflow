import { type KeyboardEvent, type ReactNode, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { SanitizedMarkdown } from "@/components/core/sanitizedMarkdown";
import { cn } from "@/utils/utils";

export interface ChatTurn {
  id: string;
  role: "user" | "agent";
  text: string;
  error?: boolean;
  pending?: boolean;
}

export function ChatBubble({
  turn,
  avatar,
}: {
  turn: ChatTurn;
  avatar?: ReactNode;
}) {
  if (turn.role === "user") {
    return (
      <div className="flex justify-end" data-testid="agent-chat-user-message">
        <div className="max-w-[80%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-primary px-4 py-2.5 text-sm text-primary-foreground">
          {turn.text}
        </div>
      </div>
    );
  }
  return (
    <div
      className="flex items-start gap-3"
      data-testid="agent-chat-agent-message"
    >
      <div className="pt-0.5">{avatar}</div>
      <div
        className={cn(
          "min-w-0 max-w-[85%] text-sm",
          turn.error &&
            "rounded-xl border border-destructive/40 bg-destructive/5 px-3 py-2 text-destructive",
        )}
      >
        {turn.error ? (
          <span className="whitespace-pre-wrap">{turn.text}</span>
        ) : turn.text ? (
          <SanitizedMarkdown
            chatMessage={turn.text}
            isEmpty={false}
            className="w-full min-w-0"
          />
        ) : (
          <TypingDots />
        )}
      </div>
    </div>
  );
}

function TypingDots() {
  return (
    <span className="flex h-6 items-center gap-1" aria-label="…">
      {[0, 150, 300].map((delay) => (
        <span
          key={delay}
          className="h-1.5 w-1.5 animate-bounce rounded-full bg-muted-foreground/60"
          style={{ animationDelay: `${delay}ms` }}
        />
      ))}
    </span>
  );
}

/** Keeps the newest turn in view as text streams in. */
export function useAutoScroll(dependency: unknown) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const node = ref.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [dependency]);
  return ref;
}

interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop?: () => void;
  busy: boolean;
  placeholder: string;
  autoFocus?: boolean;
  /** Bump to move focus into the box (e.g. after a shortcut fills it). */
  focusSignal?: number;
}

export function Composer({
  value,
  onChange,
  onSend,
  onStop,
  busy,
  placeholder,
  autoFocus,
  focusSignal,
}: ComposerProps) {
  const { t } = useTranslation();
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const node = textareaRef.current;
    if (!focusSignal || !node) return;
    node.focus();
    node.setSelectionRange(node.value.length, node.value.length);
  }, [focusSignal]);

  useEffect(() => {
    const node = textareaRef.current;
    if (!node) return;
    // Empty: fall back to rows={1}. Measuring then would size to the
    // placeholder, which wraps tall while the layout is still settling.
    if (!value) {
      node.style.height = "";
      return;
    }
    node.style.height = "auto";
    node.style.height = `${Math.min(node.scrollHeight, 200)}px`;
  }, [value]);

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      if (!busy && value.trim()) onSend();
    }
  };

  return (
    <div className="flex items-end gap-2 rounded-2xl border bg-background px-3 py-2 shadow-sm focus-within:ring-1 focus-within:ring-ring">
      <textarea
        ref={textareaRef}
        rows={1}
        value={value}
        autoFocus={autoFocus}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={handleKeyDown}
        placeholder={placeholder}
        aria-label={placeholder}
        data-testid="agent-chat-input"
        className="max-h-[200px] flex-1 resize-none bg-transparent py-1.5 text-sm outline-none placeholder:text-muted-foreground"
      />
      {busy && onStop ? (
        <button
          type="button"
          onClick={onStop}
          aria-label={t("agents.stop")}
          data-testid="agent-chat-stop"
          className="flex h-8 w-8 items-center justify-center rounded-full bg-foreground text-background"
        >
          <ForwardedIconComponent
            name="Square"
            className="h-3 w-3 fill-current"
          />
        </button>
      ) : (
        <button
          type="button"
          onClick={onSend}
          disabled={busy || !value.trim()}
          aria-label={t("agents.send")}
          data-testid="agent-chat-send"
          className="flex h-8 w-8 items-center justify-center rounded-full bg-primary text-primary-foreground transition-opacity disabled:opacity-30"
        >
          <ForwardedIconComponent name="ArrowUp" className="h-4 w-4" />
        </button>
      )}
    </div>
  );
}
