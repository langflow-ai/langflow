/**
 * Wire types for managed connections and the integration catalog.
 *
 * These mirror the backend schemas (`connection/schemas.py`,
 * `api/v1/integrations.py`), so field names stay snake_case. A distribution that
 * builds its own connections UI imports them from here rather than redeclaring
 * them and drifting.
 */

import type { ConditionalScopeRequirement } from "@/utils/connection-scopes";

export type Iso8601 = string;

export type ConnectionOwnershipMode = "user" | "instance";

export type ConnectionStatus =
  | "pending"
  | "ready"
  | "expired"
  | "revoked"
  | "error";

export type ConnectionStatusReason =
  | "credential-missing"
  | "credential-undecryptable"
  | "oauth-denied"
  | "oauth-expired"
  | "oauth-refresh-token-missing"
  | "oauth-failed";

export type ConnectionHealth = "unknown" | "healthy" | "unhealthy";

export type IntegrationIdentity = "user_delegated" | "bot" | "service";

export type ProviderRevocation =
  | "revoked"
  | "unsupported"
  | "failed"
  | "not_applicable";

/**
 * Keep in sync with CONNECTION_NAME_PATTERN and ConnectionRef.name in
 * src/lfx/src/lfx/integrations/models.py (enforced by types.test.ts).
 */
export const CONNECTION_NAME_PATTERN = /^[a-z0-9]+(?:_[a-z0-9]+)*$/;
export const CONNECTION_NAME_MAX_LENGTH = 64;

export interface ConnectionAccount {
  id: string;
  display?: string | null;
  tenant_id?: string | null;
}

export interface ExecutingIdentityDescriptor {
  identity: IntegrationIdentity;
  account?: ConnectionAccount | null;
}

/** Credential-free connection metadata; no route ever returns token material. */
export interface ConnectionRead {
  id: string;
  owner_id: string | null;
  ownership_mode: ConnectionOwnershipMode;
  provider_key: string;
  name: string;
  display_name: string;
  status: ConnectionStatus;
  status_reason?: ConnectionStatusReason | null;
  health: ConnectionHealth;
  granted_scopes: string[];
  executing_identity: ExecutingIdentityDescriptor;
  allow_non_interactive: boolean;
  has_credentials: boolean;
  health_checked_at: string | null;
  created_at: Iso8601;
  updated_at: Iso8601;
}

export interface ConnectionRevokeRead extends ConnectionRead {
  provider_revocation: ProviderRevocation;
}

export interface ConnectionCredentialWrite {
  access_token: string;
  refresh_token?: string | null;
  token_type?: string;
  expires_at?: Iso8601 | null;
}

export interface ConnectionCreate {
  provider_key: string;
  name: string;
  display_name: string;
  ownership_mode?: ConnectionOwnershipMode;
  granted_scopes?: string[];
  executing_identity: ExecutingIdentityDescriptor;
  allow_non_interactive?: boolean;
  credentials?: ConnectionCredentialWrite | null;
}

/** Write-only replacement for a provider-validated manual credential. */
export interface ConnectionTokenRenewal {
  credentials: ConnectionCredentialWrite;
  allow_non_interactive: boolean;
}

/** Only these two change without re-authorizing the provider. */
export interface ConnectionUpdate {
  display_name?: string;
  allow_non_interactive?: boolean;
}

export interface OAuthStartResponse {
  authorization_url: string;
}

/** One operator-configured registration, as the listing route returns it. */
export interface OAuthRegistrationRead {
  id: string;
  provider: string;
  profile: "user" | "bot";
  context: "self_managed" | "hosted" | "desktop";
  client_type: "confidential" | "public";
  scopes: string[];
  required_scopes?: string[];
  allowed_tenants: string[];
}

export interface OAuthRegistrationListRead {
  registrations: OAuthRegistrationRead[];
}

/** A registration a superuser saved from Settings; secrets are never returned. */
export interface SavedOAuthRegistrationRead {
  id: string;
  registration: Record<string, unknown>;
  has_secret: boolean;
  saved_by: string;
  updated_at?: Iso8601 | null;
  /**
   * active: in use since the server started; pending: saved since then and waits for a
   * restart; removed: no longer saved, in use until a restart; overridden: the server
   * environment defines the same ID.
   */
  status: "active" | "overridden" | "pending" | "removed";
}

export interface IntegrationCapabilityRead {
  id: string;
  display_name: string;
  policy_keys: string[];
  risk: string;
  required_scopes?: string[];
  conditional_scopes?: ConditionalScopeRequirement[];
  maturity: string;
  substrate: string;
  identity: IntegrationIdentity;
  auth_profile_id: string;
  deployment_contexts: string[];
  component_ref?: string | null;
  mcp_tool?: string | null;
  allowed: boolean;
  blocked_policy_key?: string | null;
}

export interface IntegrationProviderRead {
  provider_id: string;
  display_name: string;
  icon?: string | null;
  docs_url?: string | null;
  approved: boolean;
  enabled: boolean;
  connection_count: number;
  capabilities: IntegrationCapabilityRead[];
  auth_profiles?: AuthProfileRead[];
  manual_token_profiles?: ManualTokenProfileRead[];
}

/** The scopes an auth profile's registration needs whichever actions it serves. */
export interface AuthProfileRead {
  id: string;
  default_scopes: string[];
}

export interface ManualTokenProfileRead {
  id: string;
  identity: IntegrationIdentity;
  required_scopes: string[];
  requires_expiry?: boolean;
}

/** Which deployment this instance is (`LANGFLOW_CONNECTION_OAUTH_CONTEXT`). */
export type DeploymentContext = "self_managed" | "hosted" | "desktop";

/**
 * A loaded provider that organization policy keeps the caller from using. It
 * says only that the provider was turned off: never its actions, their policy
 * keys, or the configured ceiling.
 */
export interface RestrictedIntegrationProviderRead {
  provider_id: string;
  display_name: string;
  icon?: string | null;
  /** Every policy source, a plugin or license check included, reports this one reason. */
  reason: "organization_policy";
}

export interface IntegrationListRead {
  providers: IntegrationProviderRead[];
  /**
   * Providers outside the effective ceiling, or approved with every action
   * blocked. Listed for every caller; a server that predates the field omits it.
   */
  restricted_providers?: RestrictedIntegrationProviderRead[];
  /** Hosted has no Slack Socket Mode, Desktop no Slack Events API. */
  deployment_context?: DeploymentContext;
}

/** What the caller may use, and whether a plugin owns the decision. */
export interface EffectiveIntegrationPolicyRead {
  approved_provider_ids: string[];
  blocked_action_keys: string[];
  loaded_provider_ids: string[];
  unrestricted: boolean;
  managed_externally: boolean;
  policy_revision: number | null;
}

export const connectionHandle = (
  connection: Pick<ConnectionRead, "provider_key" | "name">,
): string => `${connection.provider_key}/${connection.name}`;
