import { RESTRICTED_INTEGRATIONS_GROUP } from "../constants";
import {
  getCategoriesToOpen,
  getRestrictedIntegrationsView,
  isFilteringByPort,
  type RestrictedIntegrationsViewInput,
} from "../get-restricted-integrations-view";

describe("isFilteringByPort", () => {
  const none = { filterType: undefined, filterComponent: "", filterEdge: [] };

  it("is false with no port, component, or edge filter", () => {
    expect(isFilteringByPort(none)).toBe(false);
  });

  it("is true for a port filter", () => {
    expect(
      isFilteringByPort({
        ...none,
        filterType: { type: "Message", source: "node-1" },
      }),
    ).toBe(true);
  });

  it("is true for a component filter", () => {
    expect(
      isFilteringByPort({ ...none, filterComponent: "input_output.ChatInput" }),
    ).toBe(true);
  });

  it("is true for an edge filter", () => {
    expect(
      isFilteringByPort({
        ...none,
        filterEdge: [{ family: "Message", type: "Message" }],
      }),
    ).toBe(true);
  });
});

describe("getRestrictedIntegrationsView", () => {
  const base: RestrictedIntegrationsViewInput = {
    hasRestrictedProviders: false,
    hasResults: false,
    hasBundleItems: false,
    hasSearchInput: false,
  };

  it("shows the group, not the no-results message, for a search that matches only a turned-off integration", () => {
    expect(
      getRestrictedIntegrationsView({
        ...base,
        hasSearchInput: true,
        hasRestrictedProviders: true,
      }),
    ).toEqual({ hasSidebarResults: true, hasBundleContent: true });
  });

  it("keeps the no-results message for a search that matches nothing", () => {
    expect(
      getRestrictedIntegrationsView({ ...base, hasSearchInput: true }),
    ).toEqual({ hasSidebarResults: false, hasBundleContent: false });
  });

  it("keeps the sidebar's own empty state when there is no search", () => {
    // An empty catalog keeps its own explanation even when an administrator
    // turned integrations off.
    expect(
      getRestrictedIntegrationsView({ ...base, hasRestrictedProviders: true }),
    ).toMatchObject({ hasSidebarResults: false });
  });

  it("counts the turned-off group as bundle content", () => {
    // Bundles shows, and the Discover more shortcut can point at it, even when
    // no bundle has a component of its own.
    expect(
      getRestrictedIntegrationsView({
        ...base,
        hasResults: true,
        hasRestrictedProviders: true,
      }),
    ).toEqual({ hasSidebarResults: true, hasBundleContent: true });
  });

  it("leaves palette results alone when nothing is turned off", () => {
    expect(
      getRestrictedIntegrationsView({
        ...base,
        hasResults: true,
        hasBundleItems: true,
        hasSearchInput: true,
      }),
    ).toEqual({ hasSidebarResults: true, hasBundleContent: true });
    expect(
      getRestrictedIntegrationsView({ ...base, hasResults: true }),
    ).toEqual({ hasSidebarResults: true, hasBundleContent: false });
  });
});

describe("getCategoriesToOpen", () => {
  const filtered = {
    input_output: { ChatInput: {} },
    slack: { SlackSendMessage: {} },
    jira: {},
  };

  it("opens every category with a match", () => {
    expect(
      getCategoriesToOpen(filtered, {
        search: "",
        hasRestrictedProviders: false,
      }),
    ).toEqual(["input_output", "slack"]);
  });

  it("opens the turned-off group when a search names one of its integrations", () => {
    expect(
      getCategoriesToOpen(
        { jira: {} },
        { search: "jira", hasRestrictedProviders: true },
      ),
    ).toEqual([RESTRICTED_INTEGRATIONS_GROUP]);
    expect(
      getCategoriesToOpen(filtered, {
        search: "s",
        hasRestrictedProviders: true,
      }),
    ).toEqual(["input_output", "slack", RESTRICTED_INTEGRATIONS_GROUP]);
  });

  it("leaves the group closed without a typed search", () => {
    // A port or component filter opens matching categories only.
    expect(
      getCategoriesToOpen(filtered, {
        search: "",
        hasRestrictedProviders: true,
      }),
    ).not.toContain(RESTRICTED_INTEGRATIONS_GROUP);
  });

  it("leaves the group closed when the search matches no turned-off integration", () => {
    expect(
      getCategoriesToOpen(filtered, {
        search: "slack",
        hasRestrictedProviders: false,
      }),
    ).not.toContain(RESTRICTED_INTEGRATIONS_GROUP);
  });
});
