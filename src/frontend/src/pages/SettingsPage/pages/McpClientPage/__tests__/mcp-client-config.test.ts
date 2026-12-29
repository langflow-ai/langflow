import {
  buildMcpJson,
  getAgentInstructions,
  getClaudeCodeCommand,
} from "../index";

const SERVER_URL = "http://localhost:3000";

describe("Langflow MCP Client setup", () => {
  // `claude mcp add` takes its options before `--`; after it, an `-e` becomes
  // an argument of the server's command and the variable is never set.
  it("puts every variable of the Claude Code command before the server command", () => {
    const words = getClaudeCodeCommand(SERVER_URL)
      .replace(/\\\n/g, " ")
      .split(/\s+/)
      .filter(Boolean);
    const separator = words.indexOf("--");
    const variables = words.flatMap((word, index) =>
      word === "-e" ? [index] : [],
    );

    expect(separator).toBeGreaterThan(0);
    expect(variables).toHaveLength(3);
    expect(variables.every((index) => index < separator)).toBe(true);
    expect(words.slice(separator + 1)).toEqual([
      "uvx",
      "--from",
      "lfx",
      "lfx-mcp",
    ]);
    expect(words).toContain(`LANGFLOW_SERVER_URL=${SERVER_URL}`);
    expect(words).toContain("LANGFLOW_MCP_TOOLSETS=default");
  });

  it("serves every tool group in the JSON config", () => {
    const config = JSON.parse(buildMcpJson(SERVER_URL));

    expect(config.mcpServers.langflow.env).toEqual({
      LANGFLOW_SERVER_URL: SERVER_URL,
      LANGFLOW_API_KEY: "YOUR_API_KEY", // pragma: allowlist secret
      LANGFLOW_MCP_TOOLSETS: "default",
    });
  });

  it("points Bob to the global MCP file it reads since 2.0", () => {
    const { configPath } = getAgentInstructions("bob", (key) => key);

    expect(configPath).toBe("~/.bob/settings/mcp.json");
  });
});
