import { getBaseUrl } from "@/customization/utils/urls";
import { BASE_URL_API_V2 } from "../../../constants/constants";

export const URLs = {
  TRANSACTIONS: `monitor/transactions`,
  TRACES: `monitor/traces`,
  RUNS: `monitor/runs`,
  API_KEY: `api_key`,
  FILES: `files`,
  FILE_MANAGEMENT: `files`,
  VERSION: `version`,
  MESSAGES: `monitor/messages`,
  BUILDS: `monitor/builds`,
  STORE: `store`,
  USERS: "users",
  LOGOUT: `logout`,
  LOGIN: `login`,
  SESSION: `session`,
  AUTOLOGIN: "auto_login",
  REFRESH: "refresh",
  BUILD: `build`,
  CUSTOM_COMPONENT: `custom_component`,
  FLOWS: `flows`,
  FOLDERS: `projects`,
  PROJECTS: `projects`,
  VARIABLES: `variables`,
  VALIDATE: `validate`,
  CONFIG: `config`,
  STARTER_PROJECTS: `starter-projects`,
  SIDEBAR_CATEGORIES: `sidebar_categories`,
  ALL: `all`,
  VOICE: `voice`,
  PUBLIC_FLOW: `flows/public_flow`,
  MCP: `mcp/project`,
  MCP_SERVERS: `mcp/servers`,
  A2A: `a2a`,
  KNOWLEDGE_BASE_STORAGE: `knowledge-base-storage`,
  KNOWLEDGE_BASES: `knowledge_bases`,
  DATASETS: `datasets`,
  EVALUATIONS: `evaluations`,
  EVALUATION_RUNS: `evaluation-runs`,
  MEMORIES: `memories`,
  MODELS: `models`,
  VOICE_CONTROL: `voice-control`,
  MODEL_PROVIDERS: `models/providers`,
  RUN: `run`,
  RUN_SESSION: `run/session`,
  REGISTRATION: `registration`,
  DEPLOYMENTS: `deployments`,
  DEPLOYMENT_PROVIDER_ACCOUNTS: `deployments/providers`,
  AGENTIC_ASSIST: `agentic/assist`,
  AGENTIC_ASSIST_STREAM: `agentic/assist/stream`,
  AGENTIC_ACTIONS_SCHEDULE: `agentic/actions/schedule`,
  AGENTIC_CHECK_CONFIG: `agentic/check-config`,
  AGENTIC_FILES: `agentic/files`,
  POLICY_BUNDLE: `policy-bundle`,
  MIGRATION: `migration`,
  MAINTENANCE: `maintenance`,
  UPGRADE_REPORTS: `upgrade-reports`,
  UPGRADE_REPAIRS: `upgrade-repairs`,
  CONNECTIONS: `connections`,
  TRIGGERS: `triggers`,
  INTEGRATIONS: `integrations`,
  EXTENSIONS: `extensions`,
  AUTHZ_ME_PERMISSIONS: `authz/me/permissions`,
  AUTHZ_SHARES: `authz/shares`,
} as const;

// IMPORTANT: FOLDERS endpoint now points to 'projects' for backward compatibility

export function getURL(
  key: keyof typeof URLs,
  params: Record<string, unknown> = {},
  v2: boolean = false,
) {
  let url = URLs[key];
  for (const paramKey of Object.keys(params)) {
    url += `/${params[paramKey]}`;
  }
  return `${v2 ? BASE_URL_API_V2 : getBaseUrl()}${url}`;
}

export type URLsType = typeof URLs;
