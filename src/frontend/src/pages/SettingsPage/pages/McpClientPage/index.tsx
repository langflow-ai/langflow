import { useCallback, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import { customGetHostProtocol } from "@/customization/utils/custom-get-host-protocol";
import SettingsPageHeader from "@/pages/SettingsPage/components/SettingsPageHeader";
import { cn } from "@/utils/utils";

type AgentTab = "bob" | "claude-code";

const agents: { id: AgentTab; title: string; icon: string }[] = [
  { id: "bob", title: "Bob (IBM)", icon: "Bot" },
  { id: "claude-code", title: "Claude Code", icon: "Terminal" },
];

// The server's own default: building and core workspace tools, without API keys
// or schedules. Shown so people see where to turn on more groups.
const TOOLSETS = "default";

export function buildMcpJson(serverUrl: string): string {
  return JSON.stringify(
    {
      mcpServers: {
        langflow: {
          command: "uvx",
          args: ["--from", "lfx", "lfx-mcp"],
          env: {
            LANGFLOW_SERVER_URL: serverUrl,
            LANGFLOW_API_KEY: "YOUR_API_KEY", // pragma: allowlist secret
            LANGFLOW_MCP_TOOLSETS: TOOLSETS,
          },
        },
      },
    },
    null,
    2,
  );
}

export function getAgentInstructions(
  agent: AgentTab,
  t: (key: string) => string,
): {
  configPath: string;
  steps: string[];
} {
  switch (agent) {
    case "bob":
      return {
        // Bob 2.0 moved its global MCP settings here from mcp_settings.json.
        configPath: "~/.bob/settings/mcp.json",
        steps: [
          t("settings.mcpClient.bob.step1"),
          t("settings.mcpClient.bob.step2"),
          t("settings.mcpClient.bob.step3"),
        ],
      };
    case "claude-code":
      return {
        configPath: "",
        steps: [
          t("settings.mcpClient.claudeCode.step1"),
          t("settings.mcpClient.claudeCode.step2"),
        ],
      };
  }
}

// `claude mcp add` reads its options before `--`; everything after it is the
// server's own command line, so the variables go first.
export function getClaudeCodeCommand(serverUrl: string): string {
  return `claude mcp add langflow \\
  -e LANGFLOW_SERVER_URL=${serverUrl} \\
  -e LANGFLOW_API_KEY=YOUR_API_KEY \\
  -e LANGFLOW_MCP_TOOLSETS=${TOOLSETS} \\
  -- uvx --from lfx lfx-mcp`;
}

export default function McpClientPage() {
  const { t } = useTranslation();
  const [selectedAgent, setSelectedAgent] = useState<AgentTab>("bob");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);

  // Arrow-key navigation for the agent tablist (WAI-ARIA tabs pattern):
  // selection follows focus, Home/End jump to the ends.
  const handleTabKeyDown = useCallback(
    (event: React.KeyboardEvent, index: number) => {
      const lastIndex = agents.length - 1;
      let nextIndex: number | null = null;
      if (event.key === "ArrowRight" || event.key === "ArrowDown") {
        nextIndex = index === lastIndex ? 0 : index + 1;
      } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
        nextIndex = index === 0 ? lastIndex : index - 1;
      } else if (event.key === "Home") {
        nextIndex = 0;
      } else if (event.key === "End") {
        nextIndex = lastIndex;
      }
      if (nextIndex === null) return;
      event.preventDefault();
      setSelectedAgent(agents[nextIndex].id);
      setCopiedKey(null);
      tabRefs.current[nextIndex]?.focus();
    },
    [],
  );

  const { host, protocol } = customGetHostProtocol();
  const serverUrl = `${protocol}//${host}`;

  const mcpJson = useMemo(() => buildMcpJson(serverUrl), [serverUrl]);
  const instructions = getAgentInstructions(selectedAgent, t);
  const claudeCommand = useMemo(
    () => getClaudeCodeCommand(serverUrl),
    [serverUrl],
  );

  const copyToClipboard = useCallback((text: string, key: string) => {
    if (!navigator.clipboard) return;
    navigator.clipboard.writeText(text).then(() => {
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(null), 1000);
    });
  }, []);

  return (
    <div className="flex h-full w-full flex-col gap-6">
      <SettingsPageHeader
        title={t("settings.mcpClient.title")}
        description={t("settings.mcpClient.description")}
      />

      <div className="flex flex-col gap-4">
        <div
          role="tablist"
          aria-label={t("settings.mcpClient.agentTablistLabel")}
          // overflow-x-auto: tab labels are text-nowrap, so at a 320px
          // viewport the last tab would clip off-screen with no way to reach
          // it (WCAG 1.4.10); a scrollable strip keeps every tab reachable
          // without wrapping the underline row.
          className="flex flex-row justify-start overflow-x-auto border-b border-border"
        >
          {agents.map((agent, index) => {
            const isSelected = selectedAgent === agent.id;
            return (
              <Button
                unstyled
                key={agent.id}
                ref={(el) => {
                  tabRefs.current[index] = el;
                }}
                role="tab"
                id={`mcp-client-tab-${agent.id}`}
                aria-selected={isSelected}
                aria-controls="mcp-client-tabpanel"
                // Roving tabindex: only the active tab is a tab stop; arrows
                // move within the tablist.
                tabIndex={isSelected ? 0 : -1}
                className={cn(
                  // No fixed height: the icon/text used to overflow the h-6
                  // box invisibly, and the scrollable tablist would clip it.
                  // Inset focus outline: the tab fills the scroll container's
                  // padding box, so the global +2px outline would be clipped.
                  "flex flex-row items-end gap-2 text-nowrap border-b-2 border-b-transparent px-3 py-2 text-[13px] font-medium focus-visible:-outline-offset-2",
                  isSelected
                    ? "border-b-2 border-black dark:border-b-white"
                    : "text-muted-foreground hover:text-foreground",
                )}
                onClick={() => {
                  setSelectedAgent(agent.id);
                  setCopiedKey(null);
                }}
                onKeyDown={(event) => handleTabKeyDown(event, index)}
              >
                <ForwardedIconComponent
                  name={agent.icon}
                  className="h-4 w-4"
                  aria-hidden="true"
                />
                <span>{agent.title}</span>
              </Button>
            );
          })}
        </div>

        <div
          role="tabpanel"
          id="mcp-client-tabpanel"
          aria-labelledby={`mcp-client-tab-${selectedAgent}`}
          className="flex flex-col gap-3"
        >
          <ol className="list-decimal pl-5 text-sm text-muted-foreground space-y-1">
            {instructions.steps.map((step, i) => (
              <li key={i}>{step}</li>
            ))}
          </ol>

          {selectedAgent === "claude-code" && (
            <div className="relative overflow-hidden rounded-lg border border-border bg-background">
              <div className="absolute right-3 top-3">
                <Button
                  unstyled
                  size="icon"
                  aria-label={t("settings.mcpClient.copyCommand")}
                  data-testid="copy-command-button"
                  className="h-4 w-4 text-muted-foreground hover:text-foreground"
                  onClick={() => copyToClipboard(claudeCommand, "command")}
                >
                  <ForwardedIconComponent
                    name={copiedKey === "command" ? "Check" : "Copy"}
                    className="h-4 w-4"
                    aria-hidden="true"
                  />
                </Button>
              </div>
              <pre className="overflow-x-auto p-4 text-[13px]">
                <code>{claudeCommand}</code>
              </pre>
            </div>
          )}

          {instructions.configPath && (
            <p className="text-sm text-muted-foreground">
              {t("settings.mcpClient.configFileLabel")}{" "}
              <code className="rounded bg-muted px-1.5 py-0.5 text-[13px]">
                {instructions.configPath}
              </code>
            </p>
          )}

          <div className="relative overflow-hidden rounded-lg border border-border bg-background">
            <div className="absolute right-3 top-3">
              <Button
                unstyled
                size="icon"
                aria-label={t("settings.mcpClient.copyConfig")}
                data-testid="copy-json-button"
                className="h-4 w-4 text-muted-foreground hover:text-foreground"
                onClick={() => copyToClipboard(mcpJson, "json")}
              >
                <ForwardedIconComponent
                  name={copiedKey === "json" ? "Check" : "Copy"}
                  className="h-4 w-4"
                  aria-hidden="true"
                />
              </Button>
            </div>
            <pre className="overflow-x-auto p-4 text-[13px]">
              <code>{mcpJson}</code>
            </pre>
          </div>

          <div className="flex items-start gap-2 rounded-md bg-accent-amber px-3 py-2 text-sm text-accent-amber-foreground">
            <ForwardedIconComponent
              name="Info"
              className="mt-0.5 h-4 w-4 shrink-0"
            />
            <span>
              {t("settings.mcpClient.apiKeyInfo")}{" "}
              <code className="font-semibold">login</code>{" "}
              {t("settings.mcpClient.apiKeyInfoMiddle")}{" "}
              <Link
                to="/settings/api-keys"
                className="underline hover:text-foreground"
              >
                {t("settings.mcpClient.apiKeysSettings")}
              </Link>
              .
            </span>
          </div>

          {/* The copy buttons only flip an icon; this region announces the
              result to assistive tech (WCAG 4.1.3). */}
          <span aria-live="polite" className="sr-only">
            {copiedKey ? t("settings.mcpClient.copied") : ""}
          </span>
        </div>
      </div>
    </div>
  );
}
