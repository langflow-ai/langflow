import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  useGetFlowsMCP,
  usePatchFlowsMCP,
} from "@/controllers/API/queries/mcp";
import { useGetProjectComposerUrl } from "@/controllers/API/queries/mcp/use-get-composer-url";
import { useGetInstalledMCP } from "@/controllers/API/queries/mcp/use-get-installed-mcp";
import {
  type MCPTransport,
  usePatchInstallMCP,
} from "@/controllers/API/queries/mcp/use-patch-install-mcp";
import { ENABLE_MCP_COMPOSER } from "@/customization/feature-flags";
import { customGetMCPUrl } from "@/customization/utils/custom-mcp-url";
import { useCopyToClipboard } from "@/shared/hooks/use-copy-to-clipboard";
import useAlertStore from "@/stores/alertStore";
import useAuthStore from "@/stores/authStore";
import type { InputFieldType } from "@/types/api";
import type { AuthSettingsType, MCPSettingsType } from "@/types/mcp";
import i18n from "../../../../../i18n";
import {
  buildMcpServerJson,
  extractInstalledClientNames,
  getAuthHeaders,
  MAX_MCP_SERVER_NAME_LENGTH,
  mapFlowsToTools,
  type ToolFlow,
} from "../utils/mcpServerUtils";

type InstalledMCPItem = { name?: string; available?: boolean };

type State = {
  apiKey: string;
  isGeneratingApiKey: boolean;
  loadingMCP: string[];
  authModalOpen: boolean;
  isWaitingForComposer: boolean;
  showSlowWarning: boolean;
};

const AUTH_TYPE = "oauth";

export const useMcpServer = ({
  projectId,
  folderName,
  selectedPlatform,
  selectedTransport = "streamablehttp",
}: {
  projectId: string;
  folderName?: string;
  selectedPlatform?: string;
  selectedTransport?: MCPTransport;
}) => {
  const setSuccessData = useAlertStore((s) => s.setSuccessData);
  const setErrorData = useAlertStore((s) => s.setErrorData);
  const queryClient = useQueryClient();

  const { data: mcpProjectData, isLoading: isLoadingMCPProjectData } =
    useGetFlowsMCP({ projectId });
  const { mutate: patchFlowsMCP, isPending: isPatchingFlowsMCP } =
    usePatchFlowsMCP({ project_id: projectId });

  const enableProjectComposerUrl =
    !!projectId &&
    mcpProjectData?.auth_settings?.auth_type === AUTH_TYPE &&
    ENABLE_MCP_COMPOSER &&
    !isPatchingFlowsMCP;

  const { data: composerUrlData, isLoading: isLoadingComposerUrl } =
    useGetProjectComposerUrl(
      { projectId },
      {
        enabled: enableProjectComposerUrl,
      },
    );
  const { data: installedMCPData } = useGetInstalledMCP({ projectId });
  const { mutate: patchInstallMCP } = usePatchInstallMCP({
    project_id: projectId,
  });

  const flows = mcpProjectData?.tools ?? [];
  const currentAuthSettings = mcpProjectData?.auth_settings;
  const authType = currentAuthSettings?.auth_type ?? null;
  const isOAuthProject = authType === "oauth" && ENABLE_MCP_COMPOSER;

  const [s, setS] = useState<State>({
    apiKey: "",
    isGeneratingApiKey: false,
    loadingMCP: [],
    authModalOpen: false,
    isWaitingForComposer: false,
    showSlowWarning: false,
  });

  // Clear waiting state when composer URL is loaded
  useEffect(() => {
    if (s.isWaitingForComposer && !isLoadingComposerUrl && composerUrlData) {
      setS((prev) => ({
        ...prev,
        isWaitingForComposer: false,
        showSlowWarning: false,
      }));
    }
  }, [s.isWaitingForComposer, isLoadingComposerUrl, composerUrlData]);
  // auth store selectors
  const apiKeyFromStore = useAuthStore((st) => st.apiKey);
  const isAutoLoginFromStore = useAuthStore((st) => st.autoLogin);

  const flowsMCPData = useMemo(() => mapFlowsToTools(flows), [flows]);
  const installedClients = useMemo(
    () => extractInstalledClientNames(installedMCPData),
    [installedMCPData],
  );

  const composerConnection = useMemo(() => {
    const streamableUrl =
      composerUrlData?.streamable_http_url ??
      composerUrlData?.sse_url ??
      composerUrlData?.legacy_sse_url;
    const legacyUrl =
      composerUrlData?.legacy_sse_url ?? composerUrlData?.sse_url;
    return {
      useComposer:
        isOAuthProject && composerUrlData?.uses_composer && !!streamableUrl,
      streamableHttpUrl: streamableUrl,
      legacySseUrl: legacyUrl,
    };
  }, [composerUrlData, isOAuthProject]);

  const apiUrl = useMemo(
    () => customGetMCPUrl(projectId, composerConnection, selectedTransport),
    [projectId, composerConnection, selectedTransport],
  );

  const generateApiKey = useCallback(async () => {
    try {
      setS((prev) => ({ ...prev, isGeneratingApiKey: true }));
      const { createApiKey } = await import("@/controllers/API");
      const res = await createApiKey(`MCP Server ${folderName ?? ""}`);
      if (res?.api_key) {
        setS((prev) => ({ ...prev, apiKey: res.api_key }));
      }
    } catch (e) {
      console.error("Error generating API key:", e);
      setErrorData({
        title: i18n.t("errors.errorGeneratingApiKey"),
        list: [(e as Error).message],
      });
    } finally {
      setS((prev) => ({ ...prev, isGeneratingApiKey: false }));
    }
  }, [folderName, setErrorData]);

  const { copy: copyToClipboard, isCopied } = useCopyToClipboard();

  const installClient = useCallback(
    (clientName: string, clientTitle?: string, transport?: MCPTransport) => {
      setS((p) => ({ ...p, loadingMCP: [...p.loadingMCP, clientName] }));
      patchInstallMCP(
        { client: clientName, transport },
        {
          onSuccess: () => {
            setSuccessData({
              title: i18n.t("mcp.installedSuccessfully", {
                client: clientTitle ?? clientName,
              }),
            });
            setS((p) => ({
              ...p,
              loadingMCP: p.loadingMCP.filter((n) => n !== clientName),
            }));
          },
          onError: (e) => {
            const message = (e as { message?: string })?.message ?? String(e);
            setErrorData({
              title: i18n.t("mcp.failedToInstall", {
                client: clientTitle ?? clientName,
              }),
              list: [message],
            });
            setS((p) => ({
              ...p,
              loadingMCP: p.loadingMCP.filter((n) => n !== clientName),
            }));
          },
        },
      );
    },
    [patchInstallMCP, setSuccessData, setErrorData],
  );

  const showSaveError = useCallback(
    (title: string, e: unknown) => {
      const err = e as {
        response?: { status?: number; data?: { detail?: unknown } };
        message?: string;
      };
      // A server error's detail can hold the database's address and SQL.
      const detail =
        (err?.response?.status ?? 0) < 500
          ? err?.response?.data?.detail
          : undefined;
      setErrorData({
        title,
        list: [
          typeof detail === "string" ? detail : (err?.message ?? String(e)),
        ],
      });
    },
    [setErrorData],
  );

  const handleOnNewValue = useCallback(
    (changes: Partial<InputFieldType>) => {
      if (!changes.value || !Array.isArray(changes.value)) return;

      const settings: MCPSettingsType[] = (changes.value as ToolFlow[]).map(
        (flow: ToolFlow) => ({
          id: flow.id,
          action_name: flow.name,
          action_description: flow.description,
          mcp_enabled: !!flow.status,
        }),
      );
      // Leave auth_settings out: the backend then keeps the project's stored auth.
      patchFlowsMCP(
        { settings },
        {
          onError: (e) => showSaveError(i18n.t("mcp.failedToUpdateTools"), e),
        },
      );
    },
    [patchFlowsMCP, showSaveError],
  );

  const handleAuthSave = useCallback(
    (authSettings: AuthSettingsType) => {
      const settings: MCPSettingsType[] = (flows ?? []).map((f) => ({
        id: f.id,
        action_name: f.action_name,
        action_description: f.action_description,
        mcp_enabled: f.mcp_enabled,
      }));

      // Clear cached composer URL data BEFORE making the request to ensure fresh errors are fetched
      queryClient.removeQueries({
        queryKey: ["project-composer-url", projectId],
      });

      // Set waiting state for OAuth before making the request
      if (authSettings.auth_type === "oauth") {
        setS((prev) => ({ ...prev, isWaitingForComposer: true }));
      }

      patchFlowsMCP(
        { settings, auth_settings: authSettings },
        {
          onError: (e) => {
            setS((prev) => ({ ...prev, isWaitingForComposer: false }));
            showSaveError(i18n.t("mcp.failedToUpdateAuth"), e);
          },
        },
      );
    },
    [patchFlowsMCP, flows, queryClient, projectId, showSaveError],
  );

  const authHeadersFragment = useMemo(
    () =>
      getAuthHeaders({
        enableComposer: ENABLE_MCP_COMPOSER,
        authType,
        isAutoLogin: !!isAutoLoginFromStore,
        apiKey: apiKeyFromStore || s.apiKey,
      }),
    [authType, isAutoLoginFromStore, apiKeyFromStore, s.apiKey],
  );

  const composerError = composerUrlData?.error_message ?? null;

  const mcpJson = useMemo(() => {
    return buildMcpServerJson({
      folderName,
      backendServerName: mcpProjectData?.server_name,
      selectedPlatform,
      apiUrl,
      isOAuthProject,
      authHeadersFragment,
      transport: selectedTransport,
      maxNameLength: MAX_MCP_SERVER_NAME_LENGTH,
    });
  }, [
    folderName,
    mcpProjectData?.server_name,
    selectedPlatform,
    apiUrl,
    isOAuthProject,
    authHeadersFragment,
    selectedTransport,
  ]);

  const availableMap = useMemo(() => {
    const map: Record<string, boolean> = {};
    (installedMCPData ?? []).forEach(
      (c: InstalledMCPItem | Record<string, unknown>) => {
        const name =
          (c as InstalledMCPItem)?.name ?? (c as Record<string, unknown>)?.name;
        const available = (c as Record<string, unknown>)?.available;
        if (name) map[String(name)] = !!available;
      },
    );
    return map;
  }, [installedMCPData]);

  const isInstalling = (clientName: string) =>
    s.loadingMCP.includes(clientName);

  const hasAuthentication = !!(
    currentAuthSettings?.auth_type && currentAuthSettings.auth_type !== "none"
  );
  const isAuthApiKey = ENABLE_MCP_COMPOSER
    ? authType === "apikey"
    : !isAutoLoginFromStore;
  const hasOAuthError = isOAuthProject && !!composerUrlData?.error_message;

  return {
    flows,
    flowsMCPData,
    currentAuthSettings,
    // auth / composer
    isOAuthProject,
    authType,
    hasAuthentication,
    isAuthApiKey,
    composerUrlData,
    composerError,
    hasOAuthError,
    isWaitingForComposer: s.isWaitingForComposer,
    showSlowWarning: s.showSlowWarning,
    isLoadingComposerUrl,
    // mcp json + url
    apiUrl,
    authHeadersFragment,
    mcpJson,
    // installed clients
    installedClients,
    installedMCPData,
    availableMap,
    isInstalling,
    // api key & ui
    apiKey: apiKeyFromStore || s.apiKey,
    isGeneratingApiKey: s.isGeneratingApiKey,
    generateApiKey,
    isCopied,
    copyToClipboard,
    loadingMCP: s.loadingMCP,
    installClient,
    authModalOpen: s.authModalOpen,
    setAuthModalOpen: (v: boolean) => setS((p) => ({ ...p, authModalOpen: v })),
    isLoading: isLoadingMCPProjectData || isPatchingFlowsMCP,
    handleOnNewValue,
    handleAuthSave,
  };
};
