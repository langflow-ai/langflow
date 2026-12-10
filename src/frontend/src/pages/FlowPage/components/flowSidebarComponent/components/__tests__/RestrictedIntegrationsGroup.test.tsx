import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { SidebarMenu, SidebarProvider } from "@/components/ui/sidebar";
import type { RestrictedIntegrationProviderRead } from "@/controllers/API/queries/connections/types";
import {
  RESTRICTED_INTEGRATIONS_GROUP,
  RestrictedIntegrationsGroup,
} from "../RestrictedIntegrationsGroup";

// The real tooltip, which the global setup replaces with its children, so
// the reason a keyboard user sees and the trigger's attributes are tested.
jest.mock("@/components/common/shadTooltipComponent", () =>
  jest.requireActual("@/components/common/shadTooltipComponent"),
);

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => (
    <span data-testid={`icon-${name}`} aria-hidden="true" />
  ),
}));

const JIRA: RestrictedIntegrationProviderRead = {
  provider_id: "jira",
  display_name: "Jira Cloud",
  icon: "Jira",
  reason: "organization_policy",
};
const SERVICENOW: RestrictedIntegrationProviderRead = {
  provider_id: "servicenow",
  display_name: "ServiceNow",
  icon: null,
  reason: "organization_policy",
};

const JIRA_REASON =
  "Your organization has turned off Jira Cloud. Contact your administrator.";

function Harness({
  providers = [JIRA, SERVICENOW],
  initiallyOpen = true,
  handleKeyDownInput = jest.fn(),
}: {
  providers?: RestrictedIntegrationProviderRead[];
  initiallyOpen?: boolean;
  handleKeyDownInput?: jest.Mock;
}) {
  const [openCategories, setOpenCategories] = useState<string[]>(
    initiallyOpen ? [RESTRICTED_INTEGRATIONS_GROUP] : [],
  );
  return (
    <SidebarProvider>
      <SidebarMenu>
        <RestrictedIntegrationsGroup
          providers={providers}
          openCategories={openCategories}
          setOpenCategories={setOpenCategories}
          handleKeyDownInput={handleKeyDownInput}
        />
      </SidebarMenu>
    </SidebarProvider>
  );
}

const entry = (providerId: string) =>
  screen.getByTestId(`restricted-integration-${providerId}`);

describe("RestrictedIntegrationsGroup", () => {
  it("renders nothing when no provider is turned off", () => {
    const { container } = render(<Harness providers={[]} />);

    expect(
      screen.queryByTestId("disclosure-restricted-integrations"),
    ).not.toBeInTheDocument();
    expect(container.querySelector("li")).toBeNull();
  });

  it("titles the group so the builder knows who turned these off", () => {
    render(<Harness />);

    expect(
      screen.getByTestId("disclosure-restricted-integrations"),
    ).toHaveTextContent("Turned off by your organization");
  });

  it("lists each provider by name with its icon and a lock", () => {
    render(<Harness />);

    expect(entry("jira")).toHaveTextContent("Jira Cloud");
    expect(within(entry("jira")).getByTestId("icon-Jira")).toBeInTheDocument();
    expect(within(entry("jira")).getByTestId("icon-Lock")).toBeInTheDocument();
    expect(entry("servicenow")).toHaveTextContent("ServiceNow");
    // A provider without a manifest icon still gets one.
    expect(
      within(entry("servicenow")).getByTestId("icon-Unplug"),
    ).toBeInTheDocument();
  });

  it("explains the restriction as each entry's description", () => {
    render(<Harness />);

    expect(entry("jira")).toHaveAccessibleName("Jira Cloud");
    expect(entry("jira")).toHaveAccessibleDescription(JIRA_REASON);
    expect(entry("servicenow")).toHaveAccessibleDescription(
      "Your organization has turned off ServiceNow. Contact your administrator.",
    );
  });

  it("lets a keyboard user reach an entry and read the reason", async () => {
    const user = userEvent.setup();
    render(<Harness />);

    await user.tab(); // group header
    await user.tab(); // first entry

    expect(entry("jira")).toHaveFocus();
    expect(await screen.findByRole("tooltip")).toHaveTextContent(JIRA_REASON);
  });

  it("offers nothing to drag or add", () => {
    render(<Harness />);

    const jira = entry("jira");
    expect(jira).toHaveAttribute("aria-disabled", "true");
    expect(jira).not.toHaveAttribute("draggable", "true");
    expect(
      screen.queryByRole("button", { name: /add .* to canvas/i }),
    ).not.toBeInTheDocument();
  });

  it("does not add anything on Enter or double click", () => {
    const handleKeyDownInput = jest.fn();
    render(<Harness handleKeyDownInput={handleKeyDownInput} />);

    fireEvent.keyDown(entry("jira"), { key: "Enter" });
    fireEvent.doubleClick(entry("jira"));

    // Only the group header reacts to keys, to open or close the group.
    expect(handleKeyDownInput).not.toHaveBeenCalled();
  });

  it("opens and closes like a bundle", () => {
    render(<Harness initiallyOpen={false} />);

    expect(
      screen.queryByTestId("restricted-integration-jira"),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("disclosure-restricted-integrations"));
    expect(entry("jira")).toBeInTheDocument();
  });

  it("hands the header's keys to the sidebar under the group key", () => {
    const handleKeyDownInput = jest.fn();
    render(<Harness handleKeyDownInput={handleKeyDownInput} />);

    fireEvent.keyDown(
      screen.getByTestId("disclosure-restricted-integrations"),
      { key: "Enter" },
    );

    expect(handleKeyDownInput).toHaveBeenCalledWith(
      expect.anything(),
      RESTRICTED_INTEGRATIONS_GROUP,
    );
  });
});
