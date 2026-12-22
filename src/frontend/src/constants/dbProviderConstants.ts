import type { GlobalVariable } from "@/types/global_variables";

// The stored value (env-var key) intentionally keeps its legacy name so
// existing user installations continue to read the same global variable
// after the UI rename from "Knowledge Backends" to "DB Providers".
export const ACTIVE_DB_PROVIDER_VARIABLE = "LANGFLOW_KNOWLEDGE_BACKEND";

export const OPENSEARCH_VARIABLES = {
  URL: "OPENSEARCH_URL",
  USERNAME: "OPENSEARCH_USERNAME",
  PASSWORD: "OPENSEARCH_PASSWORD", // pragma: allowlist secret
  INDEX_NAME: "OPENSEARCH_INDEX_NAME",
  VECTOR_FIELD: "OPENSEARCH_VECTOR_FIELD",
  TEXT_FIELD: "OPENSEARCH_TEXT_FIELD",
  // Boolean toggles for TLS connection behavior. Persisted as
  // "true"/"false" strings via the global-variable pipeline and
  // coerced back to booleans inside ``getDBProviderConfig``.
  USE_SSL: "OPENSEARCH_USE_SSL",
  VERIFY_CERTS: "OPENSEARCH_VERIFY_CERTS",
} as const;

export const CHROMA_CLOUD_VARIABLES = {
  TENANT: "CHROMA_TENANT",
  DATABASE: "CHROMA_DATABASE",
  API_KEY: "CHROMA_API_KEY", // pragma: allowlist secret
  REGION: "CHROMA_REGION",
} as const;

export type DBProviderId =
  | "sqlite"
  | "chroma"
  | "chroma_cloud"
  | "opensearch"
  | "astra"
  | "mongodb"
  | "postgres";

export type AvailableDBProviderId = Extract<
  DBProviderId,
  "sqlite" | "opensearch" | "postgres" | "mongodb"
>;

export type StoredDBProviderId =
  | AvailableDBProviderId
  | "chroma"
  | "chroma_cloud";

export interface DBProviderTextField {
  kind?: "text";
  label: string;
  variableKey: string;
  required: boolean;
  isSecret: boolean;
  placeholder: string;
  defaultValue?: string;
}

export interface DBProviderBooleanField {
  kind: "boolean";
  label: string;
  variableKey: string;
  helperText?: string;
  defaultValue: boolean;
}

export type DBProviderConfigField =
  | DBProviderTextField
  | DBProviderBooleanField;

export interface DBProviderOption {
  id: DBProviderId;
  label: string;
  description: string;
  icon: string;
  status: "available" | "coming_soon" | "retired";
  defaultEnabled?: boolean;
  configFields: DBProviderConfigField[];
}

export const DB_PROVIDER_OPTIONS: DBProviderOption[] = [
  {
    id: "sqlite",
    label: "SQLite Local",
    description:
      "Local vector storage bundled with Langflow. No additional configuration required.",
    icon: "database",
    status: "available",
    defaultEnabled: true,
    configFields: [],
  },
  {
    id: "opensearch",
    label: "OpenSearch",
    description:
      "External OpenSearch k-NN index for self-hosted or managed clusters.",
    icon: "OpenSearch",
    status: "available",
    configFields: [
      {
        label: "Cluster URL",
        variableKey: OPENSEARCH_VARIABLES.URL,
        required: true,
        isSecret: false,
        placeholder: "https://search.example.com:9200",
      },
      {
        // Required because the runtime OpenSearch components (KB +
        // canvas vector-store) default to basic auth and surface a
        // confusing "Auth Mode is 'basic' but username/password are
        // missing" error when the global variables aren't populated.
        // Operators with auth-less clusters or external auth (sigv4 /
        // upstream proxy) can set these env vars to a placeholder
        // value; OpenSearch ignores the credentials when auth is not
        // enforced.
        label: "Username",
        variableKey: OPENSEARCH_VARIABLES.USERNAME,
        required: true,
        isSecret: false,
        placeholder: "admin",
      },
      {
        label: "Password",
        variableKey: OPENSEARCH_VARIABLES.PASSWORD,
        required: true,
        isSecret: true,
        placeholder: "Enter OpenSearch password",
      },
      {
        // Optional. Knowledge Bases / Memory Bases now derive a unique index
        // per base from its owner and name, so this is no longer required and is not used
        // to route KB/MB storage. Kept for operators who want a shared default
        // index for other (non-KB) OpenSearch usage.
        label: "Default index name (optional)",
        variableKey: OPENSEARCH_VARIABLES.INDEX_NAME,
        required: false,
        isSecret: false,
        placeholder: "langflow_knowledge",
      },
      {
        // LangChain's OpenSearchVectorSearch stores KB embeddings under
        // ``vector_field`` (its hardwired default), so that is the field the
        // backend reads them back from. Defaulting elsewhere persisted a
        // never-written name and left ``include_embeddings`` retrieval empty.
        label: "Vector field",
        variableKey: OPENSEARCH_VARIABLES.VECTOR_FIELD,
        required: false,
        isSecret: false,
        placeholder: "vector_field",
        defaultValue: "vector_field",
      },
      {
        label: "Text field",
        variableKey: OPENSEARCH_VARIABLES.TEXT_FIELD,
        required: false,
        isSecret: false,
        placeholder: "text",
        defaultValue: "text",
      },
      {
        kind: "boolean",
        label: "Use TLS (HTTPS)",
        variableKey: OPENSEARCH_VARIABLES.USE_SSL,
        helperText:
          "Connect over HTTPS. Disable for plain-HTTP clusters. Defaults to the URL scheme when unset.",
        defaultValue: true,
      },
      {
        kind: "boolean",
        label: "Verify TLS certificate",
        variableKey: OPENSEARCH_VARIABLES.VERIFY_CERTS,
        helperText:
          "Disable for self-signed certificates (the default OpenSearch container ships one).",
        defaultValue: true,
      },
    ],
  },
  {
    // Environment-driven: pgVector is configured from the server's
    // PGVECTOR_CONNECTION_STRING, not from the UI. No editable fields — the
    // card only reflects whether it's reachable (via test-connection) and lets
    // the user make it active, exactly like SQLite Local.
    id: "postgres",
    label: "Postgres pgVector",
    description:
      "Postgres pgVector is set up automatically from your server's environment configuration — there's nothing to enter here. When it's available, your knowledge bases and memory bases use it automatically.",
    icon: "Postgres",
    status: "available",
    configFields: [],
  },
  {
    id: "astra",
    label: "Astra DB",
    description: "Managed Cassandra vector storage.",
    icon: "AstraDB",
    status: "coming_soon",
    configFields: [],
  },
  {
    id: "mongodb",
    label: "MongoDB Atlas",
    description: "Atlas Vector Search backend.",
    icon: "MongoDB",
    status: "coming_soon",
    configFields: [],
  },
];

export const AVAILABLE_DB_PROVIDER_OPTIONS = DB_PROVIDER_OPTIONS.filter(
  (
    provider,
  ): provider is DBProviderOption & {
    id: AvailableDBProviderId;
  } => provider.status === "available",
);

export function getGlobalVariableValue(
  variables: GlobalVariable[],
  name: string,
): string | undefined {
  const value = variables.find((variable) => variable.name === name)?.value;
  return typeof value === "string" && value.trim() ? value : undefined;
}

export function hasGlobalVariableValue(
  variables: GlobalVariable[],
  name: string,
): boolean {
  const variable = variables.find((entry) => entry.name === name);
  if (!variable) return false;
  if (variable.has_value !== undefined) return variable.has_value;
  // Credential values are masked in API responses, so without an explicit
  // `has_value` signal we fail closed rather than assume a secret is stored —
  // a stale empty row must never enable a remote provider.
  return Boolean(getGlobalVariableValue(variables, name));
}

/**
 * Parse a global-variable value as a boolean. Accepts "true"/"false"
 * (case-insensitive) and the numeric "1"/"0" forms; falls back to
 * ``defaultValue`` for anything else (including "" / undefined).
 *
 * Centralized here so the settings page and the KB-config resolver
 * agree on what a stored "true" means — silently treating "false" as
 * ``Boolean("false") === true`` was the original Python footgun this
 * pipeline replaces.
 */
export function parseBooleanGlobalVariable(
  variables: GlobalVariable[],
  name: string,
  defaultValue: boolean,
): boolean {
  const raw = getGlobalVariableValue(variables, name);
  if (raw === undefined) return defaultValue;
  const normalized = raw.trim().toLowerCase();
  if (normalized === "true" || normalized === "1") return true;
  if (normalized === "false" || normalized === "0") return false;
  return defaultValue;
}

/** Preserve the environment configuration signal from servers that expose only their default. */
function isEnvProvisionedDefault(
  providerType: StoredDBProviderId,
  serverDefaultBackend: string | undefined,
): boolean {
  return (
    (providerType === "opensearch" ||
      providerType === "postgres" ||
      providerType === "mongodb") &&
    serverDefaultBackend === providerType
  );
}

/**
 * Whether a picker may offer this provider. MongoDB Atlas has no setup card yet, so it is
 * offered only where the server already defaults to it.
 */
export function isDBProviderSelectable(
  provider: DBProviderOption,
  serverDefaultBackend: string | undefined,
): boolean {
  return (
    provider.status === "available" ||
    (provider.id === "mongodb" && serverDefaultBackend === "mongodb")
  );
}

/** Resolve the selected provider from saved preferences and server configuration. */
export function getActiveDBProvider(
  variables: GlobalVariable[],
  localVectorStoreAvailable = true,
  serverDefaultBackend?: string,
  configuredBackends: readonly string[] = [],
): AvailableDBProviderId {
  const configuredProvider = getGlobalVariableValue(
    variables,
    ACTIVE_DB_PROVIDER_VARIABLE,
  );
  if (
    (configuredProvider === "opensearch" ||
      configuredProvider === "postgres") &&
    isDBProviderConfigured(
      configuredProvider,
      variables,
      localVectorStoreAvailable,
      serverDefaultBackend,
      configuredBackends,
    )
  )
    return configuredProvider;
  // An operator who pinned local SQLite on a deployment that allows it keeps it.
  if (configuredProvider === "sqlite" && localVectorStoreAvailable)
    return "sqlite";
  // Nothing usable was activated in DB Providers: follow the backend the server
  // resolves for a create request that names none, so the UI never offers a
  // store the deployment did not provision (e.g. pgVector on an OpenSearch-only
  // deployment).
  if (
    serverDefaultBackend === "postgres" ||
    serverDefaultBackend === "opensearch" ||
    serverDefaultBackend === "mongodb"
  )
    return serverDefaultBackend;
  // SQLite writes vectors to the serving box's own disk, which the
  // production profile refuses. When it's unavailable, fall back to the
  // environment-driven pgVector rather than a local store the create endpoint would
  // reject with 422 (pgVector's own connectivity is re-validated server-side).
  if (!localVectorStoreAvailable) return "postgres";
  return "sqlite";
}

export function getDBProviderOption(
  providerId: DBProviderId | string | undefined,
): DBProviderOption {
  if (providerId === "chroma" || providerId === "chroma_cloud") {
    return {
      id: providerId,
      label:
        providerId === "chroma_cloud"
          ? "Chroma Cloud (migration required)"
          : "Chroma Local (migration required)",
      description:
        "This provider was retired in 1.13. Check upgrade migration status before using this store.",
      icon: "database",
      status: "retired",
      configFields: [],
    };
  }
  return (
    DB_PROVIDER_OPTIONS.find((provider) => provider.id === providerId) ??
    DB_PROVIDER_OPTIONS[0]
  );
}

export type DBProviderConfigValue = string | boolean;

/**
 * OpenSearch TLS toggles for ``backend_config``. A toggle the operator saved
 * always wins. Otherwise it defaults to ``true`` for a URL stored as a Langflow
 * variable, but is *omitted* when the URL is not a variable (it comes from the
 * ``OPENSEARCH_URL`` environment variable): the UI cannot see that scheme, and
 * the backend derives SSL from it, whereas a hard-coded ``true`` would force
 * HTTPS onto an ``http://`` cluster.
 */
function booleanToggles(
  variables: GlobalVariable[],
): Record<string, DBProviderConfigValue> {
  const urlFromVariable =
    getGlobalVariableValue(variables, OPENSEARCH_VARIABLES.URL) !== undefined;
  const toggles: Record<string, DBProviderConfigValue> = {};
  for (const [key, variableName] of [
    ["use_ssl", OPENSEARCH_VARIABLES.USE_SSL],
    ["verify_certs", OPENSEARCH_VARIABLES.VERIFY_CERTS],
  ] as const) {
    if (
      urlFromVariable ||
      getGlobalVariableValue(variables, variableName) !== undefined
    ) {
      toggles[key] = parseBooleanGlobalVariable(variables, variableName, true);
    }
  }
  return toggles;
}

/** Build provider config while preserving environment-derived OpenSearch TLS defaults. */
export function getDBProviderConfig(
  providerType: StoredDBProviderId,
  variables: GlobalVariable[],
): Record<string, DBProviderConfigValue> {
  if (providerType !== "opensearch") {
    return {};
  }

  return {
    url_variable: OPENSEARCH_VARIABLES.URL,
    username_variable: OPENSEARCH_VARIABLES.USERNAME,
    password_variable: OPENSEARCH_VARIABLES.PASSWORD,
    // Intentionally NOT setting ``index_name``: pinning the single global
    // OPENSEARCH_INDEX_NAME into every base's config made all Knowledge Bases /
    // Memory Bases share one index (cross-base retrieval + collection-level
    // deletion). The backend now derives a unique index per KB from its owner
    // and name when ``index_name`` is absent, the same way pgvector names each
    // KB's table. Operators pointing a base at a pre-existing
    // external index can still set ``index_name`` explicitly downstream.
    vector_field:
      getGlobalVariableValue(variables, OPENSEARCH_VARIABLES.VECTOR_FIELD) ??
      "vector_field",
    text_field:
      getGlobalVariableValue(variables, OPENSEARCH_VARIABLES.TEXT_FIELD) ??
      "text",
    // Resolve booleans on the client so the backend always sees real
    // ``bool`` values; otherwise ``bool("false")`` evaluates to ``True``
    // in Python and silently flips the toggle.
    ...booleanToggles(variables),
  };
}

/**
 * Translate a frontend provider UI ID to the backend API ``backend_type``
 * string. ``"chroma_cloud"`` maps to ``"chroma"`` because the backend
 * disambiguates local vs. cloud via ``backend_config["mode"]``.
 */
export function toAPIBackendType(frontendId: StoredDBProviderId): string {
  return frontendId === "chroma_cloud" ? "chroma" : frontendId;
}

/**
 * Re-hydrate a stored ``(backend_type, backend_config)`` pair from the
 * server into the frontend's UI provider ID. The DB always stores
 * ``backend_type = "chroma"`` for both local and cloud Chroma; the
 * ``mode`` key in ``backend_config`` is the discriminator.
 */
export function resolveUIBackendType(
  backendType: string | undefined,
  backendConfig: Record<string, unknown> | undefined,
): StoredDBProviderId {
  if (backendType === "sqlite") return "sqlite";
  if (backendType === "opensearch") return "opensearch";
  if (backendType === "postgres") return "postgres";
  if (backendType === "mongodb") return "mongodb";
  // Already a frontend UI ID — pass through directly.
  if (backendType === "chroma_cloud") return "chroma_cloud";
  // Server always stores "chroma" for both modes; mode discriminates.
  if (backendType === "chroma" && backendConfig?.["mode"] === "cloud")
    return "chroma_cloud";
  return "chroma";
}

/** Check whether deployment policy, saved credentials and activation permit this provider. */
export function isDBProviderConfigured(
  providerType: StoredDBProviderId,
  variables: GlobalVariable[],
  localVectorStoreAvailable = true,
  serverDefaultBackend?: string,
  configuredBackends: readonly string[] = [],
): boolean {
  if (providerType === "chroma" || providerType === "chroma_cloud")
    return false;
  if (providerType === "sqlite") {
    // SQLite is only a usable target when the deployment allows local
    // vector storage. On the production profile it isn't, so report it as
    // unconfigured — pickers then disable it and create-time validation blocks
    // it (instead of the server rejecting the request with a 422).
    return localVectorStoreAvailable;
  }

  if (configuredBackends.includes(providerType)) return true;
  if (isEnvProvisionedDefault(providerType, serverDefaultBackend)) return true;

  // Older servers, which report no default, can still enable pgVector through
  // explicit activation. Any other server would refuse it.
  if (providerType === "postgres") {
    return (
      serverDefaultBackend === undefined &&
      getGlobalVariableValue(variables, ACTIVE_DB_PROVIDER_VARIABLE) ===
        "postgres"
    );
  }

  // Atlas has no fields to fill in here, so only the server can say it is set up.
  if (providerType === "mongodb") return false;

  const provider = getDBProviderOption(providerType);
  // Boolean fields always have a defined default, so they don't gate
  // "configured" status — only required text fields do.
  return provider.configFields
    .filter(
      (field): field is DBProviderTextField =>
        field.kind !== "boolean" && field.required,
    )
    .every((field) => {
      if (field.isSecret) {
        return hasGlobalVariableValue(variables, field.variableKey);
      }
      return Boolean(getGlobalVariableValue(variables, field.variableKey));
    });
}

/** Resolve a new base's default provider and variable-backed configuration. */
export function getDefaultDBProviderConfig(
  variables: GlobalVariable[],
  localVectorStoreAvailable = true,
  serverDefaultBackend?: string,
  configuredBackends: readonly string[] = [],
): {
  backendType: AvailableDBProviderId;
  backendConfig: Record<string, DBProviderConfigValue>;
} {
  const backendType = getActiveDBProvider(
    variables,
    localVectorStoreAvailable,
    serverDefaultBackend,
    configuredBackends,
  );
  return {
    backendType,
    backendConfig: getDBProviderConfig(backendType, variables),
  };
}
