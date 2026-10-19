import axios from "axios";
import {
  DEFAULT_ASSISTANT_MAX_MESSAGE_LENGTH,
  DEFAULT_POLLING_INTERVAL,
  DEFAULT_TIMEOUT,
  normalizeTriggerPollingInterval,
} from "@/constants/constants";
import { EventDeliveryType } from "@/constants/enums";
import { recomputeComponentsToUpdateIfNeeded } from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useUtilityStore } from "@/stores/utilityStore";
import type {
  ComponentRetirement,
  useQueryFunctionType,
} from "../../../../types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

// Base config - common fields shared by all responses
interface BaseConfig {
  type: "public" | "full";
  frontend_timeout: number;
  max_file_size_upload: number;
  // Absent from servers older than the public upload route.
  public_max_file_size_upload?: number;
  event_delivery: EventDeliveryType;
  voice_mode_available: boolean;
  allow_custom_components: boolean;
  substitute_outdated_component_code?: boolean;
  catalog_governance_enabled: boolean;
  mcp_base_url: string;
  // Runtime mirror of LANGFLOW_ENABLE_EXTENSION_RELOAD — see utilityStore.enableExtensionReload.
  enable_extension_reload: boolean;
}

// Public config = base config (unauthenticated users get only base fields)
export type PublicConfigResponse = BaseConfig;

// Full config = base + authenticated-only fields
export interface ConfigResponse extends BaseConfig {
  auto_saving: boolean;
  auto_saving_interval: number;
  health_check_max_retries: number;
  feature_flags: Record<string, unknown>;
  webhook_polling_interval: number;
  /** Milliseconds between trigger state polls (backend default 5000, minimum 1000). */
  trigger_polling_interval?: number;
  serialization_max_items_length: number;
  webhook_auth_enable: boolean;
  default_folder_name: string;
  hide_getting_started_progress: boolean;
  embedded_mode: boolean;
  hide_logout_button: boolean;
  hide_new_project_button: boolean;
  hide_new_flow_button: boolean;
  hide_starter_projects: boolean;
  mcp_servers_locked: boolean;
  retired_components?: Record<string, ComponentRetirement>;
  custom_component_admin_only: boolean;
  a2a_enabled: boolean;
  agentic_experience: boolean;
  // Absent from servers older than the voice assistant.
  voice_controll?: boolean;
  flow_history_enabled?: boolean;
  assistant_max_message_length: number;
  local_vector_store_available: boolean;
  /** Backend a new KB/MB lands on when none is named: postgres | opensearch | sqlite. */
  default_vector_store_backend?: string;
  configured_vector_store_backends?: string[];
  /** Component types an administrator blocked. Authenticated callers only:
   *  the public response deliberately withholds the policy contents. */
  blocked_component_types?: string[];
  /** True when the server records per-component run data. Absent from
   *  servers older than the run inspector. */
  native_tracing_enabled?: boolean;
}

// Union type for the response (can be either public or full config)
export type ConfigResponseType = PublicConfigResponse | ConfigResponse;

// Type guard to check if response is full config (uses type discriminator)
export const isFullConfig = (
  config: ConfigResponseType,
): config is ConfigResponse => {
  return config.type === "full";
};

export const useGetConfig: useQueryFunctionType<
  undefined,
  ConfigResponseType
> = (options) => {
  const setAutoSaving = useFlowsManagerStore((state) => state.setAutoSaving);
  const setAutoSavingInterval = useFlowsManagerStore(
    (state) => state.setAutoSavingInterval,
  );
  const setHealthCheckMaxRetries = useFlowsManagerStore(
    (state) => state.setHealthCheckMaxRetries,
  );
  const setMaxFileSizeUpload = useUtilityStore(
    (state) => state.setMaxFileSizeUpload,
  );
  const setPublicMaxFileSizeUpload = useUtilityStore(
    (state) => state.setPublicMaxFileSizeUpload,
  );
  const setSerializationMaxItemsLength = useUtilityStore(
    (state) => state.setSerializationMaxItemsLength,
  );
  const setFeatureFlags = useUtilityStore((state) => state.setFeatureFlags);
  const setWebhookPollingInterval = useUtilityStore(
    (state) => state.setWebhookPollingInterval,
  );
  const setTriggerPollingInterval = useUtilityStore(
    (state) => state.setTriggerPollingInterval,
  );
  const setEventDelivery = useUtilityStore((state) => state.setEventDelivery);
  const setWebhookAuthEnable = useUtilityStore(
    (state) => state.setWebhookAuthEnable,
  );
  const setDefaultFolderName = useUtilityStore(
    (state) => state.setDefaultFolderName,
  );
  const setHideGettingStartedProgress = useUtilityStore(
    (state) => state.setHideGettingStartedProgress,
  );
  const setAllowCustomComponents = useUtilityStore(
    (state) => state.setAllowCustomComponents,
  );
  const setSubstituteOutdatedComponentCode = useUtilityStore(
    (state) => state.setSubstituteOutdatedComponentCode,
  );
  const setBlockedComponentTypes = useUtilityStore(
    (state) => state.setBlockedComponentTypes,
  );
  const setCatalogGovernanceEnabled = useUtilityStore(
    (state) => state.setCatalogGovernanceEnabled,
  );
  const setMcpBaseUrl = useUtilityStore((state) => state.setMcpBaseUrl);
  const setEnableExtensionReload = useUtilityStore(
    (state) => state.setEnableExtensionReload,
  );
  const setEmbeddedMode = useUtilityStore((state) => state.setEmbeddedMode);
  const setHideLogoutButton = useUtilityStore(
    (state) => state.setHideLogoutButton,
  );
  const setHideNewProjectButton = useUtilityStore(
    (state) => state.setHideNewProjectButton,
  );
  const setHideNewFlowButton = useUtilityStore(
    (state) => state.setHideNewFlowButton,
  );
  const setHideStarterProjects = useUtilityStore(
    (state) => state.setHideStarterProjects,
  );
  const setMcpServersLocked = useUtilityStore(
    (state) => state.setMcpServersLocked,
  );
  const setCustomComponentAdminOnly = useUtilityStore(
    (state) => state.setCustomComponentAdminOnly,
  );
  const setA2aEnabled = useUtilityStore((state) => state.setA2aEnabled);
  const setVoiceControlEnabled = useUtilityStore(
    (state) => state.setVoiceControlEnabled,
  );
  const setAgenticExperienceEnabled = useUtilityStore(
    (state) => state.setAgenticExperienceEnabled,
  );
  const setNativeTracingEnabled = useUtilityStore(
    (state) => state.setNativeTracingEnabled,
  );
  const setFlowHistoryEnabled = useUtilityStore(
    (state) => state.setFlowHistoryEnabled,
  );
  const setAssistantMaxMessageLength = useUtilityStore(
    (state) => state.setAssistantMaxMessageLength,
  );
  const setVectorStoreConfig = useUtilityStore(
    (state) => state.setVectorStoreConfig,
  );

  const { query } = UseRequestProcessor();

  const getConfigFn = async () => {
    // Authenticated requests get the full ConfigResponse; unauthenticated ones
    // get the limited PublicConfigResponse.
    const response = await api.get<ConfigResponseType>(`${getURL("CONFIG")}`);
    const data = response["data"];
    if (data) {
      // Set timeout (present in both response types)
      const timeoutInMilliseconds = data.frontend_timeout
        ? data.frontend_timeout * 1000
        : DEFAULT_TIMEOUT;
      axios.defaults.baseURL = "";
      axios.defaults.timeout = timeoutInMilliseconds;

      // Set fields present in both public and full config
      setMaxFileSizeUpload(data.max_file_size_upload);
      setPublicMaxFileSizeUpload(
        data.public_max_file_size_upload ?? data.max_file_size_upload,
      );
      setEventDelivery(data.event_delivery ?? EventDeliveryType.STREAMING);
      const allowCustomComponents = data.allow_custom_components ?? true;
      setAllowCustomComponents(allowCustomComponents);
      setSubstituteOutdatedComponentCode(
        data.substitute_outdated_component_code ?? true,
      );
      setCatalogGovernanceEnabled(Boolean(data.catalog_governance_enabled));
      setMcpBaseUrl(data.mcp_base_url ?? "");
      setEnableExtensionReload(Boolean(data.enable_extension_reload));
      useUtilityStore.setState({
        retiredComponents: isFullConfig(data)
          ? (data.retired_components ?? {})
          : {},
      });
      recomputeComponentsToUpdateIfNeeded();

      // Set authenticated-only fields if present (full config)
      if (isFullConfig(data)) {
        // Authenticated only: the public response withholds the policy
        // contents, and an anonymous caller has no editor to inform.
        setBlockedComponentTypes(
          Array.isArray(data.blocked_component_types)
            ? data.blocked_component_types.filter(
                (type): type is string => typeof type === "string",
              )
            : [],
        );
        setAutoSaving(data.auto_saving);
        setAutoSavingInterval(data.auto_saving_interval);
        setHealthCheckMaxRetries(data.health_check_max_retries);
        setFeatureFlags(data.feature_flags ?? {});
        setSerializationMaxItemsLength(data.serialization_max_items_length);
        setWebhookPollingInterval(
          data.webhook_polling_interval ?? DEFAULT_POLLING_INTERVAL,
        );
        setTriggerPollingInterval(
          normalizeTriggerPollingInterval(data.trigger_polling_interval),
        );
        setWebhookAuthEnable(data.webhook_auth_enable ?? true);
        setDefaultFolderName(data.default_folder_name ?? "Starter Project");
        setHideGettingStartedProgress(
          data.hide_getting_started_progress ?? false,
        );
        // Embedded mode flags
        setEmbeddedMode(data.embedded_mode ?? false);
        setHideLogoutButton(data.hide_logout_button ?? false);
        setHideNewProjectButton(data.hide_new_project_button ?? false);
        setHideNewFlowButton(data.hide_new_flow_button ?? false);
        setHideStarterProjects(data.hide_starter_projects ?? false);
        setMcpServersLocked(data.mcp_servers_locked ?? false);
        setCustomComponentAdminOnly(data.custom_component_admin_only ?? false);
        setA2aEnabled(data.a2a_enabled ?? false);
        setAgenticExperienceEnabled(data.agentic_experience ?? true);
        setVoiceControlEnabled(data.voice_controll ?? false);
        // A server without the field writes no run records the canvas can read.
        setNativeTracingEnabled(data.native_tracing_enabled ?? false);
        setFlowHistoryEnabled(data.flow_history_enabled ?? false);
        setAssistantMaxMessageLength(
          data.assistant_max_message_length ??
            DEFAULT_ASSISTANT_MAX_MESSAGE_LENGTH,
        );
        setVectorStoreConfig({
          localVectorStoreAvailable: data.local_vector_store_available ?? true,
          defaultVectorStoreBackend: data.default_vector_store_backend,
          configuredVectorStoreBackends:
            data.configured_vector_store_backends ?? [],
        });
      }
    }
    return data;
  };

  const queryResult = query(["useGetConfig"], getConfigFn, {
    refetchOnWindowFocus: false,
    ...options,
  });

  return queryResult;
};
