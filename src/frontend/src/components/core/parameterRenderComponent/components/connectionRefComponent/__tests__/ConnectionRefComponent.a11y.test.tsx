import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import {
  listConnections,
  listIntegrations,
} from "@/controllers/API/queries/connections/api";
import useAuthStore from "@/stores/authStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { axe } from "@/utils/a11y-test";
import ConnectionRefComponent from "..";

jest.mock("@/controllers/API/queries/connections/api", () => ({
  listConnections: jest.fn(),
  listIntegrations: jest.fn(),
}));
jest.mock(
  "@/pages/SettingsPage/pages/ConnectionsPage/components/AddConnectionDialog",
  () => ({ __esModule: true, default: () => null }),
);

function renderField() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <span id="field-label">Google connection</span>
      <ConnectionRefComponent
        id="connection-field"
        value=""
        editNode={false}
        disabled={false}
        handleOnNewValue={jest.fn()}
        provider="google"
        requiredScopes={[]}
        ariaLabelledBy="field-label"
      />
    </QueryClientProvider>,
  );
}

describe("ConnectionRefComponent accessibility", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useAuthStore.setState({ userData: { id: "user-1" } as never });
    useFlowsManagerStore.setState({ currentFlowId: "flow-1" });
    jest.mocked(listConnections).mockResolvedValue([]);
  });

  it("should_have_no_axe_violations_with_add_connection_under_an_empty_field", async () => {
    jest.mocked(listIntegrations).mockResolvedValue({
      providers: [
        {
          provider_id: "google",
          display_name: "Google",
          approved: true,
          enabled: false,
          connection_count: 0,
          capabilities: [],
        },
      ],
      restricted_providers: [],
    });
    const { container } = renderField();

    const add = await screen.findByTestId(
      "add-connection-inline-connection-field",
    );

    // Every empty field's button has the same name; the field label says
    // which provider it is for.
    expect(add).toHaveAccessibleName("Add connection");
    expect(add).toHaveAccessibleDescription("Google connection");
    expect(await axe(container)).toHaveNoViolations();
  });

  it("should_have_no_axe_violations_for_a_turned_off_provider", async () => {
    jest.mocked(listIntegrations).mockResolvedValue({
      providers: [],
      restricted_providers: [
        {
          provider_id: "google",
          display_name: "Google",
          icon: "Google",
          reason: "organization_policy",
        },
      ],
    });
    const { container } = renderField();

    await screen.findByTestId("connection-restricted-connection-field");

    // The label names the field; the restriction describes it.
    expect(screen.getByRole("combobox")).toHaveAccessibleName(
      "Google connection",
    );
    expect(screen.getByRole("combobox")).toHaveAccessibleDescription(
      "Your organization has turned off Google. Contact your administrator.",
    );
    expect(await axe(container)).toHaveNoViolations();
  });
});
