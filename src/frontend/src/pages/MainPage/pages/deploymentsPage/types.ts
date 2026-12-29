import type { WatsonxFlowEligibilityIssue } from "./helpers/watsonx-flow-eligibility";

export type DeploymentProviderType = "watsonx" | "kubernetes" | "fly";

export const DEFAULT_FLOW_NAME = "Flow";
export const UNKNOWN_FLOW_NAME = "Unknown flow";
export const WXO_PROVIDER_KEY = "watsonx-orchestrate";
export const FLY_PROVIDER_KEY = "fly";
export const FLY_DEFAULT_ORG_SLUG = "personal";

export interface EnvVarEntry {
  id: string;
  key: string;
  value: string;
  globalVar?: boolean;
}

export interface ConnectionItem {
  id: string;
  connectionId: string;
  name: string;
  environment?: string;
  variableCount: number;
  isNew: boolean;
  environmentVariables: Record<string, string>;
  globalVarKeys?: Set<string>;
}

export interface DeploymentProvider {
  id: string;
  type: DeploymentProviderType;
  name: string;
  icon: string;
}

/** The providers a deployment can be created on, in the order they are offered. */
export const DEPLOYMENT_PROVIDERS: (DeploymentProvider & {
  providerKey: string;
})[] = [
  {
    id: "watsonx",
    type: "watsonx",
    name: "watsonx Orchestrate",
    icon: "WatsonxOrchestrate",
    providerKey: WXO_PROVIDER_KEY,
  },
  {
    id: "fly",
    type: "fly",
    name: "Fly.io",
    icon: "Fly",
    providerKey: FLY_PROVIDER_KEY,
  },
];

export function getProviderKeyForType(type: DeploymentProviderType): string {
  return (
    DEPLOYMENT_PROVIDERS.find((provider) => provider.type === type)
      ?.providerKey ?? WXO_PROVIDER_KEY
  );
}

export function getDeploymentProviderByKey(
  providerKey: string | null | undefined,
): DeploymentProvider | undefined {
  return DEPLOYMENT_PROVIDERS.find(
    (provider) => provider.providerKey === providerKey,
  );
}

/** True when the wizard is creating a deployment on Fly.io. */
export function isFlyDeploymentTarget(
  selectedProvider: DeploymentProvider | null,
  selectedInstance: ProviderAccount | null,
): boolean {
  if (selectedInstance)
    return selectedInstance.provider_key === FLY_PROVIDER_KEY;
  return selectedProvider?.type === "fly";
}

export interface ProviderAccount {
  id: string;
  name: string;
  provider_key: string;
  provider_data?: Record<string, unknown> | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ProviderCredentials {
  name: string;
  provider_key: string;
  url: string;
  api_key: string;
  /** Fly.io only: the organization that owns the deployed apps. */
  org_slug?: string;
}

export type DeploymentType = "agent" | "mcp";

export interface SelectedFlowVersion {
  key: string;
  flowId: string;
  flowName?: string;
  versionId: string;
  versionTag: string;
  /** Undefined means unchecked; null means checked and eligible. */
  wxoEligibilityIssue?: WatsonxFlowEligibilityIssue | null;
}

export function getSelectedFlowVersionKey(flowId: string, versionId: string) {
  return `${flowId}:${versionId}`;
}

export function getDefaultDeploymentToolName(flowName: string) {
  const trimmedFlowName = flowName.trim() || DEFAULT_FLOW_NAME;
  return trimmedFlowName;
}

export interface Deployment {
  id: string;
  provider_id: string;
  provider_key?: string;
  description?: string | null;
  type: DeploymentType;
  created_at: string | null;
  updated_at: string | null;
  provider_data?: DeploymentProviderData | null;
  resource_key: string;
  attached_count: number;
  flow_version_ids?: string[];
}

export interface DeploymentProviderData extends Record<string, unknown> {
  display_name: string;
  name: string;
  environments?: string[];
  llm?: string | null;
  /** Fly.io only. */
  app_name?: string;
  url?: string;
  region?: string | null;
  state?: string | null;
  healthy?: boolean | null;
}

/** One flow served by a Fly.io deployment. */
export interface FlyDeployedFlow {
  name: string;
  endpoint_name: string;
  run_url: string;
}

/** What Fly.io returns once, when a deployment is created. */
export interface FlyDeploymentCreateResult {
  app_name: string;
  url: string;
  api_key: string;
  flows: FlyDeployedFlow[];
}

export function getDeploymentDisplayName(deployment: Deployment | null) {
  if (!deployment) return "";
  return deployment.provider_data?.display_name ?? "";
}

export interface SnapshotUpdateResponse {
  flow_version_id: string;
  provider_snapshot_id: string;
}
