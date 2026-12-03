import { useEffect, useMemo, useRef, useState } from "react";
import Markdown, { type Components } from "react-markdown";
import rehypeMathjax from "rehype-mathjax/browser";
import rehypeRaw from "rehype-raw";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import { InlineArtifactBlock } from "@/components/core/chatComponents/artifact/inline-artifact-block";
import CodeTabsComponent from "@/components/core/codeTabsComponent";
import { preprocessChatMessage } from "@/utils/markdownUtils";
import { markdownSanitizeSchema } from "@/utils/sanitizeSchema";
import { cn } from "@/utils/utils";
import { useRenderedFences } from "./hooks/use-rendered-fences";

type SanitizedMarkdownProps = {
  chatMessage: string;
  isEmpty: boolean;
  emptyMessage?: string;
  className?: string;
  /**
   * Render a ```mermaid / ```svg / ```html block as the thing it describes
   * instead of as source. Opt-in per call site, and only the chat transcript
   * opts in: this renderer also draws the message editor's preview and the
   * artifact panel's own markdown view, where a sandboxed frame would be a
   * diagram inside an edit box or a frame nested in the panel.
   */
  renderDocuments?: boolean;
};

/**
 * Shared component for rendering sanitized markdown content
 * Uses rehype-sanitize to prevent XSS attacks while allowing safe HTML/markdown
 */
export const SanitizedMarkdown = ({
  chatMessage,
  isEmpty,
  emptyMessage,
  className,
  renderDocuments = false,
}: SanitizedMarkdownProps) => {
  const markdownRef = useRef<HTMLDivElement>(null);
  const [showWarning, setShowWarning] = useState(false);

  // Memoize preprocessing to avoid repeated work on re-renders
  const processedChatMessage = useMemo(() => {
    // Short-circuit for empty messages
    if (!chatMessage || chatMessage.trim() === "") {
      return "";
    }

    // Process the chat message to handle <think> tags and clean up tables
    return preprocessChatMessage(chatMessage);
  }, [chatMessage]);

  const resolveFence = useRenderedFences(processedChatMessage, renderDocuments);

  // Check if rendered content is empty after sanitization
  useEffect(() => {
    if (markdownRef.current && processedChatMessage && !isEmpty) {
      const textContent = markdownRef.current.textContent?.trim() || "";
      // Check for media/layout elements that don't have text content
      const hasMediaElements =
        markdownRef.current.querySelector("img, hr, video, audio") !== null;
      const hasContent = textContent.length > 0 || hasMediaElements;
      setShowWarning(!hasContent);
    } else {
      setShowWarning(false);
    }
  }, [processedChatMessage, isEmpty]);

  // Memoised so the mapped element types keep their identity between
  // renders. A fresh `components` object is a fresh component type for every
  // mapped node, which React unmounts and remounts: with a streaming message
  // that rebuilt every already-finished block's iframe on every token.
  const markdownComponents = useMemo<Components>(
    () => ({
      // Spread first, then pin target/rel, so a raw-HTML anchor that
      // arrives with its own target/rel cannot opt out of noopener.
      // Matches the link handling every other Markdown site here uses.
      a: ({ node, ...props }) => (
        <a {...props} target="_blank" rel="noopener noreferrer">
          {props.children}
        </a>
      ),
      p({ node, ...props }) {
        return (
          <p className="w-fit max-w-full my-1.5 last:mb-0 first:mt-0">
            {props.children}
          </p>
        );
      },
      ol({ node, ...props }) {
        return <ol className="max-w-full">{props.children}</ol>;
      },
      ul({ node, ...props }) {
        return <ul className="max-w-full mb-2">{props.children}</ul>;
      },
      pre({ node, ...props }) {
        return <>{props.children}</>;
      },
      hr({ node, ...props }) {
        return <hr className="w-full mt-3 mb-5 border-border" {...props} />;
      },
      h3({ node, ...props }) {
        return <h3 className={cn("mt-4", props.className)} {...props} />;
      },
      table: ({ node, ...props }) => {
        return (
          <div className="max-w-full overflow-hidden rounded-xl border border-border/70 bg-primary-foreground shadow-sm">
            <div className="max-h-[600px] w-full overflow-auto p-4">
              <table className="!my-0 w-full">{props.children}</table>
            </div>
          </div>
        );
      },
      // biome-ignore lint/suspicious/noExplicitAny: pre-existing react-markdown override; proper type cleanup out of scope for this PR
      code: ({ node, className, children, ...props }: any) => {
        let content = children as string;
        if (
          Array.isArray(children) &&
          children.length === 1 &&
          typeof children[0] === "string"
        ) {
          content = children[0] as string;
        }
        if (typeof content === "string") {
          if (content.length) {
            if (content[0] === "▍") {
              return <span className="form-modal-markdown-span"></span>;
            }

            // Specifically handle <think> tags that were wrapped in backticks
            if (content === "<think>" || content === "</think>") {
              return <span>{content}</span>;
            }
          }

          // react-markdown v8+ removed the `inline` prop. Detect a
          // fenced code block by the presence of either a
          // `language-X` className (hinted block) or multi-line
          // content (unhinted block). Anything else is inline
          // backtick code — rendering it as a `<div>`/`<pre>`
          // CodeTabsComponent inside a markdown `<p>` triggers the
          // 'div cannot be a descendant of p' hydration error.
          const match = /language-(\w+)/.exec(className || "");
          const isBlock = match !== null || (content?.includes("\n") ?? false);

          const code = String(content).replace(/\n$/, "");
          const fence = match
            ? resolveFence(match[1], node?.position?.start?.line)
            : null;
          if (fence) {
            return (
              <InlineArtifactBlock
                kind={fence.kind}
                language={match?.[1] ?? ""}
                content={code}
                defaultTab={fence.defaultTab}
                isStreaming={fence.isStreaming}
              />
            );
          }

          return isBlock ? (
            <CodeTabsComponent
              language={(match && match[1]) || ""}
              code={String(content).replace(/\n$/, "")}
            />
          ) : (
            <code className={className} {...props}>
              {content}
            </code>
          );
        }
      },
    }),
    [resolveFence],
  );

  return (
    <div ref={markdownRef} className={className}>
      {showWarning && (
        <div className="text-muted-foreground text-sm p-2 border border-warning bg-warning/30 rounded mb-2">
          ⚠️ The response was filtered by security sanitization and cannot be
          displayed.
        </div>
      )}
      {!showWarning && (
        <Markdown
          remarkPlugins={[remarkGfm]}
          rehypePlugins={[
            rehypeMathjax,
            rehypeRaw,
            [rehypeSanitize, markdownSanitizeSchema],
          ]}
          className={cn(
            "markdown prose flex w-full max-w-full flex-col items-baseline text-sm font-normal word-break-break-word dark:prose-invert",
            isEmpty ? "text-muted-foreground" : "text-primary",
          )}
          components={markdownComponents}
        >
          {isEmpty ? emptyMessage || "" : processedChatMessage}
        </Markdown>
      )}
    </div>
  );
};
