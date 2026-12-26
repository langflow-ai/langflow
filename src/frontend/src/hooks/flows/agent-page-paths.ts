import {
  ENABLE_FILE_MANAGEMENT,
  ENABLE_KNOWLEDGE_BASES,
  ENABLE_TRIGGERS,
} from "@/customization/feature-flags";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const SETTINGS_PATHS: Record<string, string> = {
  settings: "/settings/general",
  global_variables: "/settings/global-variables",
  model_providers: "/settings/model-providers",
  database_providers: "/settings/db-providers",
  mcp_servers: "/settings/mcp-servers",
  connections: "/settings/connections",
  mcp_client: "/settings/mcp-client",
  api_keys: "/settings/api-keys",
  shortcuts: "/settings/shortcuts",
  messages: "/settings/messages",
};

type PageFlags = { evals: boolean };

/**
 * The route for a page an agent asked to open, or null when this Langflow does not
 * serve it. Only known page names map to a route, so a request never chooses an address.
 */
export function agentPagePath(
  page: string,
  flowId: string | null,
  flags: PageFlags,
): string | null {
  if (Object.hasOwn(SETTINGS_PATHS, page)) return SETTINGS_PATHS[page];
  switch (page) {
    case "flows":
      return "/flows";
    case "components":
      return "/components";
    case "project_mcp_server":
      return "/mcp";
    case "flow":
      return flowId && UUID_PATTERN.test(flowId) ? `/flow/${flowId}` : null;
    case "files":
      return ENABLE_FILE_MANAGEMENT ? "/assets/files" : null;
    case "knowledge_bases":
      return ENABLE_FILE_MANAGEMENT && ENABLE_KNOWLEDGE_BASES
        ? "/assets/knowledge-bases"
        : null;
    case "datasets":
      return flags.evals ? "/assets/datasets" : null;
    case "evaluations":
      return flags.evals ? "/assets/evaluations" : null;
    case "triggers":
      return ENABLE_TRIGGERS ? "/settings/triggers" : null;
    default:
      return null;
  }
}
