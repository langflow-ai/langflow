import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { PROVIDER_POLICY_STALE_TIME_MS } from "../../../helpers/provider-scope";
import { connectionsKeys } from "../keys";
import type { IntegrationListRead, IntegrationProviderRead } from "../types";
import {
  buildIntegrationAvailability,
  useIntegrationAvailability,
} from "../use-integration-availability";

const mockListIntegrations = jest.fn();

jest.mock("../api", () => ({
  listIntegrations: (...args: unknown[]) => mockListIntegrations(...args),
}));

const provider = (
  overrides: Partial<IntegrationProviderRead> = {},
): IntegrationProviderRead => ({
  provider_id: "slack",
  display_name: "Slack",
  icon: "Slack",
  approved: true,
  enabled: false,
  connection_count: 0,
  capabilities: [],
  ...overrides,
});

const JIRA = {
  provider_id: "jira",
  display_name: "Jira Cloud",
  icon: "Jira",
  reason: "organization_policy" as const,
};

const catalog: IntegrationListRead = {
  providers: [
    provider(),
    provider({
      provider_id: "google",
      display_name: "Google",
      icon: null,
      enabled: true,
      connection_count: 2,
    }),
  ],
  restricted_providers: [JIRA],
};

const wrapperFor =
  (client: QueryClient) =>
  ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);

const newClient = () =>
  new QueryClient({ defaultOptions: { queries: { retry: false } } });

describe("buildIntegrationAvailability", () => {
  it("indexes usable providers by id with their connection count", () => {
    const { available, restricted } = buildIntegrationAvailability(catalog);

    expect(available.get("slack")).toEqual({
      providerId: "slack",
      displayName: "Slack",
      icon: "Slack",
      connectionCount: 0,
    });
    expect(available.get("google")).toMatchObject({
      displayName: "Google",
      icon: null,
      connectionCount: 2,
    });
    expect(restricted).toEqual([JIRA]);
  });

  it("keeps a restricted provider out of the usable map", () => {
    const { available } = buildIntegrationAvailability(catalog);

    expect(available.has("jira")).toBe(false);
  });

  it("knows nothing before the catalog answers", () => {
    const { available, restricted } = buildIntegrationAvailability(undefined);

    expect(available.size).toBe(0);
    expect(restricted).toEqual([]);
  });

  it("reads a response without the restricted list as none", () => {
    const { restricted } = buildIntegrationAvailability({ providers: [] });

    expect(restricted).toEqual([]);
  });
});

describe("useIntegrationAvailability", () => {
  beforeEach(() => mockListIntegrations.mockReset());

  it("reads the catalog for the flow and caches it under the scoped key", async () => {
    mockListIntegrations.mockResolvedValue(catalog);
    const client = newClient();

    const { result } = renderHook(
      () => useIntegrationAvailability({ flowId: "flow-1" }),
      { wrapper: wrapperFor(client) },
    );

    await waitFor(() => expect(result.current.query.isSuccess).toBe(true));
    expect(mockListIntegrations).toHaveBeenCalledWith({
      flowId: "flow-1",
      projectId: undefined,
    });
    expect(
      client.getQueryData(
        connectionsKeys.integrations(undefined, false, { flowId: "flow-1" }),
      ),
    ).toEqual(catalog);
    expect(result.current.available.get("slack")?.connectionCount).toBe(0);
    expect(result.current.restricted).toEqual([JIRA]);
  });

  it("shares one read between every consumer of the same flow", async () => {
    mockListIntegrations.mockResolvedValue(catalog);
    const client = newClient();
    const wrapper = wrapperFor(client);

    const first = renderHook(
      () => useIntegrationAvailability({ flowId: "flow-1" }),
      { wrapper },
    );
    const second = renderHook(
      () => useIntegrationAvailability({ flowId: "flow-1" }),
      { wrapper },
    );

    await waitFor(() =>
      expect(first.result.current.query.isSuccess).toBe(true),
    );
    await waitFor(() =>
      expect(second.result.current.query.isSuccess).toBe(true),
    );
    expect(mockListIntegrations).toHaveBeenCalledTimes(1);
  });

  it("treats the catalog as current for the provider-policy window", async () => {
    mockListIntegrations.mockResolvedValue(catalog);
    const client = newClient();

    const { result } = renderHook(
      () => useIntegrationAvailability({ flowId: "flow-1" }),
      { wrapper: wrapperFor(client) },
    );

    await waitFor(() => expect(result.current.query.isSuccess).toBe(true));
    // With the default stale time of zero, fresh data is stale at once and a
    // remount would spend another read of the shared budget.
    expect(result.current.query.isStale).toBe(false);
    const observer = client.getQueryCache().find({
      queryKey: connectionsKeys.integrations(undefined, false, {
        flowId: "flow-1",
      }),
    })?.observers[0];
    expect(observer?.options.staleTime).toBe(PROVIDER_POLICY_STALE_TIME_MS);
    expect(observer?.options.refetchOnWindowFocus).toBe(false);
  });

  it("does not read the catalog while disabled", () => {
    const client = newClient();

    const { result } = renderHook(
      () =>
        useIntegrationAvailability({ flowId: "flow-1" }, { enabled: false }),
      { wrapper: wrapperFor(client) },
    );

    expect(mockListIntegrations).not.toHaveBeenCalled();
    expect(result.current.available.size).toBe(0);
    expect(result.current.restricted).toEqual([]);
  });

  it("reports no state when the catalog fails, so callers do not guess", async () => {
    mockListIntegrations.mockRejectedValue(new Error("429"));
    const client = new QueryClient({
      defaultOptions: { queries: { retryDelay: 0 } },
    });

    const { result } = renderHook(
      () => useIntegrationAvailability({ flowId: "flow-1" }),
      { wrapper: wrapperFor(client) },
    );

    await waitFor(() => expect(result.current.query.isError).toBe(true));
    expect(result.current.available.size).toBe(0);
    expect(result.current.restricted).toEqual([]);
  });
});

describe("connectionsKeys.integrations", () => {
  it("keeps the unscoped key unchanged", () => {
    expect(connectionsKeys.integrations()).toEqual([
      "connections",
      "integrations",
      "*",
      "visible",
    ]);
    expect(connectionsKeys.integrations("slack", true, {})).toEqual([
      "connections",
      "integrations",
      "slack",
      "with-blocked",
    ]);
  });

  it("separates each flow and project scope", () => {
    expect(
      connectionsKeys.integrations(undefined, false, { flowId: "flow-1" }),
    ).toEqual([
      "connections",
      "integrations",
      "*",
      "visible",
      "flow-1",
      undefined,
    ]);
    expect(
      connectionsKeys.integrations(undefined, false, {
        projectId: "project-1",
      }),
    ).toEqual([
      "connections",
      "integrations",
      "*",
      "visible",
      undefined,
      "project-1",
    ]);
  });

  it("stays under the connections prefix so a connection change refreshes it", () => {
    expect(
      connectionsKeys
        .integrations(undefined, false, { flowId: "flow-1" })
        .slice(0, connectionsKeys.all.length),
    ).toEqual([...connectionsKeys.all]);
  });
});
