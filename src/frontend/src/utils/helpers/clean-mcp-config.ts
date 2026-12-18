/**
 * Configuration object for MCP server that may contain sensitive data
 */
export type MCPServerConfig = {
  command?: string;
  url?: string;
  args?: string[];
  env?: Record<string, string>;
  headers?: Record<string, string>;
  api_key?: string;
  apiKey?: string;
  token?: string;
  access_token?: string;
  authorization?: string;
  [key: string]: unknown;
};

/**
 * MCP server value object containing name and config
 */
export type MCPServerValue = {
  name: string;
  config?: MCPServerConfig;
  [key: string]: unknown;
};

// Match credential names across case and common separator conventions.
const credentialNames = new Set([
  "accesstoken",
  "apikey",
  "auth",
  "authorization",
  "authtoken",
  "bearertoken",
  "clientassertion",
  "clientsecret",
  "codeverifier",
  "cookie",
  "idtoken",
  "key",
  "oauthclientsecret",
  "oauthtoken",
  "passwd",
  "password",
  "privatekey",
  "proxyauthorization",
  "refreshtoken",
  "secret",
  "sessiontoken",
  "sig",
  "signature",
  "token",
  "xamzcredential",
  "xamzsecuritytoken",
  "xamzsignature",
  "xapikey",
  "xauthtoken",
  "xgoogcredential",
  "xgoogsignature",
]);

const isCredentialName = (name: string): boolean =>
  credentialNames.has(name.replace(/[-_]/g, "").toLowerCase());

const scrubDraftUrl = (value: string): string => {
  try {
    const url = new URL(value);
    if (!url.host) return "";
    const credentials = [...url.searchParams.keys()].filter(isCredentialName);
    if (!url.username && !url.password && !url.hash && !credentials.length) {
      return value;
    }
    url.username = "";
    url.password = "";
    url.hash = "";
    for (const name of credentials) url.searchParams.delete(name);
    return url.href;
  } catch {
    return "";
  }
};

const absoluteUrl = /^[a-z][a-z\d+.-]*:\/\//i;

const scrubDraftArgs = (args: string[]): void => {
  for (let index = 0; index < args.length; index++) {
    const arg = args[index];
    if (typeof arg !== "string") {
      args[index] = "";
      continue;
    }
    if (absoluteUrl.test(arg.trimStart())) {
      args[index] = scrubDraftUrl(arg);
      continue;
    }

    const separator = arg.indexOf("=");
    const name = separator === -1 ? arg : arg.slice(0, separator);
    const isHeader = name === "--header" || name === "-H";

    // The generated mcp-proxy command uses --headers NAME VALUE.
    if (name === "--headers" && separator === -1) {
      index += 2;
      if (index < args.length) args[index] = "";
    } else if (isHeader || isCredentialName(name)) {
      if (separator !== -1) {
        args[index] = `${name}=`;
      } else if (name.startsWith("-")) {
        index++;
        if (index < args.length) args[index] = "";
      }
    } else if (separator !== -1 && name.startsWith("--")) {
      const value = arg.slice(separator + 1);
      if (absoluteUrl.test(value.trimStart())) {
        args[index] = `${name}=${scrubDraftUrl(value)}`;
      }
    }
  }
};

/**
 * Cleans sensitive data from MCP (Model Context Protocol) server configuration.
 *
 * This function removes sensitive authentication data that should not be exported,
 * including:
 * - Headers (may contain API keys, authorization tokens)
 * - Environment variables (may contain secrets)
 * - Command arguments (may contain sensitive parameters)
 * - API keys, tokens, and authorization fields
 *
 * @param mcpValue - The MCP server configuration object
 * @param options.forDraft - Preserve launch arguments after scrubbing named credentials
 * @returns The cleaned configuration with sensitive data removed
 */
export function cleanMcpConfig(
  mcpValue: MCPServerValue,
  { forDraft = false }: { forDraft?: boolean } = {},
): MCPServerValue {
  // If no config object exists, return as-is
  if (!mcpValue?.config || typeof mcpValue.config !== "object") {
    return mcpValue;
  }

  const config = mcpValue.config;

  // Remove headers that may contain API keys or auth tokens
  if (config.headers) {
    config.headers = {};
  }

  // Remove environment variables that may contain secrets
  if (config.env) {
    config.env = {};
  }

  if (Array.isArray(config.args)) {
    if (forDraft) scrubDraftArgs(config.args);
    else config.args = [];
  }

  if (forDraft && config.url !== undefined) {
    config.url =
      typeof config.url === "string" ? scrubDraftUrl(config.url) : "";
  }

  // Clear any API key fields
  if (config.api_key || config.apiKey) {
    delete config.api_key;
    delete config.apiKey;
  }

  // Clear authorization fields
  if (config.authorization) {
    delete config.authorization;
  }

  // Clear token fields
  if (config.token || config.access_token) {
    delete config.token;
    delete config.access_token;
  }

  return mcpValue;
}
