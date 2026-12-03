import axios, {
  type AxiosError,
  type AxiosInstance,
  type AxiosRequestConfig,
} from "axios";
import * as fetchIntercept from "fetch-intercept";
import { useEffect } from "react";
import { IS_AUTO_LOGIN } from "@/constants/constants";
import { baseURL } from "@/customization/constants";
import { useCustomApiHeaders } from "@/customization/hooks/use-custom-api-headers";
import { customShouldSkipAuthRefresh } from "@/customization/utils/custom-should-skip-auth-refresh";
import {
  getAxiosWithCredentials,
  getFetchCredentials,
} from "@/customization/utils/get-fetch-credentials";
import useAuthStore from "@/stores/authStore";
import { useUtilityStore } from "@/stores/utilityStore";
import { BuildStatus, type EventDeliveryType } from "../../constants/enums";
import useAlertStore from "../../stores/alertStore";
import useFlowStore from "../../stores/flowStore";
import { checkDuplicateRequestAndStoreRequest } from "./helpers/check-duplicate-requests";
import { useLogout, useRefreshAccessToken } from "./queries/auth";

// Create a new Axios instance
const api: AxiosInstance = axios.create({
  baseURL: baseURL,
  withCredentials: getAxiosWithCredentials(),
});

// URL fragments for auth-maintenance endpoints. A 401/403 on any of these
// must NOT trigger the refresh-then-retry branch — that path itself goes
// through this same axios instance, so retrying would recurse. Exported
// for unit testing.
export const AUTH_MAINTENANCE_PATHS = [
  "/refresh",
  "/login",
  "/logout",
  "/auto_login",
];

export function isAuthMaintenanceURL(url: string | undefined): boolean {
  if (!url) return false;
  return AUTH_MAINTENANCE_PATHS.some((path) => {
    const idx = url.indexOf(path);
    if (idx === -1) return false;
    const charAfter = url[idx + path.length];
    return (
      charAfter === undefined ||
      charAfter === "/" ||
      charAfter === "?" ||
      charAfter === "#"
    );
  });
}

// External hosts we must not attach our own headers to.
const EXTERNAL_DOMAINS = [
  "https://raw.githubusercontent.com",
  "https://api.github.com",
  "https://api.segment.io",
  "https://cdn.sprig.com",
];

export function isExternalURL(url: string): boolean {
  try {
    const parsedURL = new URL(url);
    return EXTERNAL_DOMAINS.some((domain) => parsedURL.origin === domain);
  } catch (_e) {
    return false;
  }
}

/** The init object our fetch interceptor hands back, with headers as a plain map. */
export type FetchRequestInit = Omit<RequestInit, "headers"> & {
  headers?: Record<string, string>;
};

/**
 * Adds the client headers to a same-origin `fetch`.
 *
 * `fetch(url)` and `fetch(url, {})` are both legal, so neither the init object
 * nor its `headers` can be assumed to exist — assuming them threw a TypeError
 * before any request left the browser. Callers that already pass headers keep
 * the object they own, headers and all; only the missing pieces are created.
 */
export function applyFetchRequestHeaders(
  url: string,
  config: FetchRequestInit | undefined,
  customHeaders: Record<string, string>,
): [string, FetchRequestInit | undefined] {
  if (isExternalURL(url)) return [url, config];

  const nextConfig: FetchRequestInit = config ?? {};
  nextConfig.headers ??= {};
  for (const [key, value] of Object.entries(customHeaders)) {
    nextConfig.headers[key] = value;
  }
  // The axios interceptor below sets this too, but the canvas runs flows through
  // fetch, not axios: AG-UI's HttpAgent issues a raw fetch and never touches the
  // axios instance. Without this the client attribute is absent on the one surface
  // it exists to identify. See the axios copy for what the value means.
  nextConfig.headers["x-langflow-client"] = "playground";

  return [url, nextConfig];
}

function ApiInterceptor() {
  const autoLogin = useAuthStore((state) => state.autoLogin);
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const accessToken = useAuthStore((state) => state.accessToken);
  const authenticationErrorCount = useAuthStore(
    (state) => state.authenticationErrorCount,
  );
  const setAuthenticationErrorCount = useAuthStore(
    (state) => state.setAuthenticationErrorCount,
  );

  const { mutate: mutationLogout } = useLogout();
  const { mutateAsync: mutationRenewAccessToken } = useRefreshAccessToken();
  const isLoginPage = location.pathname.includes("login");
  const customHeaders = useCustomApiHeaders();

  const setHealthCheckTimeout = useUtilityStore(
    (state) => state.setHealthCheckTimeout,
  );

  useEffect(() => {
    const unregister = fetchIntercept.register({
      // Browser automatically sends cookies with requests (including HttpOnly cookies)
      // No need to manually add Authorization header from cookies
      request: (url, config) =>
        applyFetchRequestHeaders(url, config, customHeaders),
    });

    const interceptor = api.interceptors.response.use(
      (response) => {
        setHealthCheckTimeout(null);
        return response;
      },
      async (error: AxiosError) => {
        const isAuthenticationError =
          error?.response?.status === 403 || error?.response?.status === 401;

        const shouldRetryRefresh =
          (isAuthenticationError && !IS_AUTO_LOGIN) ||
          (isAuthenticationError && !autoLogin && autoLogin !== undefined);

        if (shouldRetryRefresh) {
          // Edition overlays can mark specific 403s as "authenticated but
          // gated" (e.g. forced password change) so we don't refresh/logout.
          if (customShouldSkipAuthRefresh(error)) {
            return Promise.reject(error);
          }
          if (
            error?.config?.url?.includes("github") ||
            error?.config?.url?.includes("public")
          ) {
            return Promise.reject(error);
          }
          // Auth-maintenance endpoints must not trigger refresh themselves.
          // The refresh mutation uses this same axios instance, so if
          // ``/refresh`` returns 401 (expired refresh token) it would
          // re-enter this branch and recurse. Same for login/logout/
          // auto_login. Reject the original failure and let the caller
          // (typically the refresh mutation's catch block) drive logout.
          if (isAuthMaintenanceURL(error?.config?.url)) {
            await clearBuildVerticesState(error);
            return Promise.reject(error);
          }
          const stillRefresh = checkErrorCount();
          if (!stillRefresh) {
            return Promise.reject(error);
          }

          try {
            await tryToRenewAccessToken(error);
          } catch {
            // Refresh failed (already logged + logout dispatched in the
            // helper). Reject with the original error so callers see a
            // clean failure instead of a swallowed undefined response.
            await clearBuildVerticesState(error);
            return Promise.reject(error);
          }
          await clearBuildVerticesState(error);
          return await remakeRequest(error);
        }

        await clearBuildVerticesState(error);

        // Non-recoverable failure path: always reject so callers and
        // React Query see a real error rather than an undefined response.
        // This used to silently swallow auth errors under AUTO_LOGIN,
        // producing infinite "Loading models…" spinners on fresh installs.
        return Promise.reject(error);
      },
    );

    const isAuthorizedURL = (url) => {
      const authorizedDomains = [
        "https://raw.githubusercontent.com/langflow-ai/langflow_examples/main/examples",
        "https://api.github.com/repos/langflow-ai/langflow_examples/contents/examples",
        "https://api.github.com/repos/langflow-ai/langflow",
        "auto_login",
      ];

      const authorizedEndpoints = ["auto_login"];

      try {
        const parsedURL = new URL(url);
        const isDomainAllowed = authorizedDomains.some(
          (domain) => parsedURL.origin === new URL(domain).origin,
        );
        const isEndpointAllowed = authorizedEndpoints.some((endpoint) =>
          parsedURL.pathname.includes(endpoint),
        );

        return isDomainAllowed || isEndpointAllowed;
      } catch (_e) {
        // Invalid URL
        return false;
      }
    };

    // Request interceptor to add custom headers
    // Browser automatically sends cookies (including HttpOnly) with requests
    const requestInterceptor = api.interceptors.request.use(
      async (config) => {
        const controller = new AbortController();
        try {
          checkDuplicateRequestAndStoreRequest(config);
        } catch (e) {
          const error = e as Error;
          controller.abort(error.message);
          console.error(error.message);
        }

        const currentOrigin = window.location.origin;
        const requestUrl = new URL(config?.url as string, currentOrigin);

        const urlIsFromCurrentOrigin = requestUrl.origin === currentOrigin;
        if (urlIsFromCurrentOrigin) {
          for (const [key, value] of Object.entries(customHeaders)) {
            config.headers[key] = value;
          }
          // Tells the backend which client this run came from, for the operator's traces. The
          // playground calls the same public API a user's own script would, so the route cannot
          // distinguish them and the caller has to say. Advisory only: it is self-reported and
          // the server ignores anything outside its known vocabulary, so never rely on it for
          // access decisions.
          config.headers["x-langflow-client"] = "playground";
        }

        return {
          ...config,
          signal: controller.signal,
        };
      },
      (error) => {
        return Promise.reject(error);
      },
    );

    return () => {
      // Clean up the interceptors when the component unmounts
      api.interceptors.response.eject(interceptor);
      api.interceptors.request.eject(requestInterceptor);
      unregister();
    };
  }, [accessToken, setErrorData, customHeaders, autoLogin]);

  function checkErrorCount(): boolean {
    if (isLoginPage) return false;

    setAuthenticationErrorCount(authenticationErrorCount + 1);

    if (authenticationErrorCount > 3) {
      setAuthenticationErrorCount(0);
      mutationLogout();
      return false;
    }

    return true;
  }

  async function tryToRenewAccessToken(error: AxiosError) {
    if (isLoginPage) throw error;
    if (error.config?.headers) {
      for (const [key, value] of Object.entries(customHeaders)) {
        error.config.headers[key] = value;
      }
    }
    try {
      await mutationRenewAccessToken(undefined);
      setAuthenticationErrorCount(0);
    } catch (refreshError) {
      console.error(refreshError);
      const isNetworkError =
        (refreshError as AxiosError)?.response === undefined;
      if (!isNetworkError) {
        mutationLogout();
      }
      throw refreshError;
    }
  }

  async function clearBuildVerticesState(error) {
    if (error?.response?.status === 500) {
      const vertices = useFlowStore.getState().verticesBuild;
      useFlowStore
        .getState()
        .updateBuildStatus(vertices?.verticesIds ?? [], BuildStatus.BUILT);
      useFlowStore.getState().setIsBuilding(false);
    }
  }

  async function remakeRequest(error: AxiosError) {
    const originalRequest = error.config as AxiosRequestConfig;

    // Return the full AxiosResponse so when this value resolves the
    // outer interceptor promise, callers see a normal axios response and
    // can read ``response.data`` as usual. Returning ``response.data``
    // here would double-unwrap and produce ``undefined`` at the call site.
    return axios.request(originalRequest);
  }

  return null;
}

export type StreamingRequestParams = {
  method: string;
  url: string;
  onData: (event: object) => Promise<boolean>;
  onDataBatch?: (events: object[]) => Promise<boolean>;
  body?: object;
  onError?: (statusCode: number) => void;
  onNetworkError?: (error: Error) => void;
  buildController: AbortController;
  eventDeliveryConfig?: EventDeliveryType;
};

// Helper function to sanitize JSON strings
function sanitizeJsonString(jsonStr: string): string {
  // Replace NaN with null (valid JSON)
  return jsonStr
    .replace(/:\s*NaN\b/g, ": null")
    .replace(/\[\s*NaN\s*\]/g, "[null]")
    .replace(/,\s*NaN\s*,/g, ", null,")
    .replace(/,\s*NaN\s*\]/g, ", null]");
}

async function performStreamingRequest({
  method,
  url,
  onData,
  onDataBatch,
  body,
  onError,
  onNetworkError,
  buildController,
}: StreamingRequestParams) {
  const headers = {
    "Content-Type": "application/json",
    // this flag is fundamental to ensure server stops tasks when client disconnects
    Connection: "close",
  };

  const params: RequestInit = {
    method: method,
    headers: headers,
    signal: buildController.signal,
    credentials: getFetchCredentials(),
  };
  if (body) {
    params.body = JSON.stringify(body);
  }
  let current: string[] = [];
  const textDecoder = new TextDecoder();

  try {
    const response = await fetch(url, params);
    if (!response.ok) {
      if (onError) {
        onError(response.status);
      } else {
        throw new Error("Error in streaming request.");
      }
    }
    if (response.body === null) {
      return;
    }
    const reader = response.body.getReader();
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      const decodedChunk = textDecoder.decode(value);
      const all = decodedChunk.split("\n\n");

      // Parse all complete events from this chunk first
      const parsedEvents: object[] = [];
      for (const string of all) {
        if (string.endsWith("}")) {
          const allString = current.join("") + string;
          try {
            const sanitizedJson = sanitizeJsonString(allString);
            parsedEvents.push(JSON.parse(sanitizedJson));
            current = [];
          } catch (_e) {
            current.push(string);
          }
        } else {
          current.push(string);
        }
      }

      // Dispatch: batch callback processes all chunk events at once,
      // otherwise fall back to per-event processing.
      if (onDataBatch && parsedEvents.length > 0) {
        const shouldContinue = await onDataBatch(parsedEvents);
        if (!shouldContinue) {
          buildController.abort();
          return;
        }
      } else {
        for (const data of parsedEvents) {
          const shouldContinue = await onData(data);
          if (!shouldContinue) {
            buildController.abort();
            return;
          }
        }
      }
    }
    if (current.length > 0) {
      const allString = current.join("");
      if (allString) {
        const sanitizedJson = sanitizeJsonString(allString);
        const data = JSON.parse(sanitizedJson);
        await onData(data);
      }
    }
  } catch (e: unknown) {
    if (onNetworkError) {
      onNetworkError(e as Error);
    } else {
      throw e;
    }
  }
}

export { ApiInterceptor, api, performStreamingRequest };
