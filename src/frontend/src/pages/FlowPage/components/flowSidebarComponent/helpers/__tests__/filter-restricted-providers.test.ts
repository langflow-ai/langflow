import type { RestrictedIntegrationProviderRead } from "@/controllers/API/queries/connections/types";
import { filterRestrictedProviders } from "../filter-restricted-providers";

const restricted = (
  provider_id: string,
  display_name: string,
): RestrictedIntegrationProviderRead => ({
  provider_id,
  display_name,
  icon: null,
  reason: "organization_policy",
});

const JIRA = restricted("jira", "Jira Cloud");
const SERVICENOW = restricted("servicenow", "ServiceNow");

describe("filterRestrictedProviders", () => {
  it("lists every provider when there is no search", () => {
    const providers = [JIRA, SERVICENOW];

    expect(filterRestrictedProviders(providers, "")).toBe(providers);
    expect(filterRestrictedProviders(providers, "   ")).toBe(providers);
  });

  it("matches the display name regardless of case and spacing", () => {
    expect(filterRestrictedProviders([JIRA, SERVICENOW], "jira")).toEqual([
      JIRA,
    ]);
    expect(filterRestrictedProviders([JIRA, SERVICENOW], "Jira Cloud")).toEqual(
      [JIRA],
    );
    expect(
      filterRestrictedProviders([JIRA, SERVICENOW], "service now"),
    ).toEqual([SERVICENOW]);
  });

  it("matches the provider id", () => {
    const microsoft = restricted("microsoft", "Microsoft 365");

    expect(filterRestrictedProviders([JIRA, microsoft], "microsoft")).toEqual([
      microsoft,
    ]);
  });

  it("returns nothing for a search that names no restricted provider", () => {
    expect(filterRestrictedProviders([JIRA, SERVICENOW], "slack")).toEqual([]);
  });
});
