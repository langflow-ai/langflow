import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import {
  listConnections,
  listIntegrations,
} from "@/controllers/API/queries/connections/api";
import { connectionsKeys } from "@/controllers/API/queries/connections/keys";
import type {
  ConnectionRead,
  IntegrationProviderRead,
  RestrictedIntegrationProviderRead,
} from "@/controllers/API/queries/connections/types";
import useAlertStore from "@/stores/alertStore";
import useAuthStore from "@/stores/authStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import ConnectionRefComponent from "../index";

jest.mock("@/controllers/API/queries/connections/api", () => ({
  listConnections: jest.fn(),
  listIntegrations: jest.fn(),
}));

// The shared dialog owns authorization and already tests its OAuth/token
// lifecycle. Keep the real dialog primitives here to exercise the canvas
// handoff and focus restoration around its public completion callback.
jest.mock(
  "@/pages/SettingsPage/pages/ConnectionsPage/components/AddConnectionDialog",
  () => ({
    __esModule: true,
    default: (
      props: import("@/pages/SettingsPage/pages/ConnectionsPage/components/AddConnectionDialog").AddConnectionDialogProps,
    ) => {
      const { Dialog, DialogContent, DialogTitle } = jest.requireActual(
        "@/components/ui/dialog",
      );
      return (
        <Dialog open={props.open} onOpenChange={props.onOpenChange}>
          <DialogContent>
            <DialogTitle>Add connection</DialogTitle>
            <p>
              {props.providers
                .map((provider) => provider.provider_id)
                .join(", ")}
            </p>
            <p>{props.deploymentContext}</p>
            <p data-testid="dialog-flow-scope">{props.providerScope?.flowId}</p>
            {props.canCreateInstance && <p>Instance sharing available</p>}
            <button type="button" onClick={() => props.onOpenChange(false)}>
              Cancel
            </button>
            <button
              type="button"
              onClick={() => {
                props.onConnected?.(mockCreatedConnection);
                props.onOpenChange(false);
              }}
            >
              Finish authorization
            </button>
          </DialogContent>
        </Dialog>
      );
    },
  }),
);

const mockListConnections = jest.mocked(listConnections);
const mockListIntegrations = jest.mocked(listIntegrations);
const GOOGLE_SEND = "https://www.googleapis.com/auth/gmail.send";
const FLOW_ID = "flow-1";
const RESTRICTED_TEXT =
  "Your organization has turned off Google Workspace. Contact your administrator.";

const google: IntegrationProviderRead = {
  provider_id: "google",
  display_name: "Google",
  approved: true,
  enabled: false,
  connection_count: 0,
  capabilities: [],
};

function connection(overrides: Partial<ConnectionRead> = {}): ConnectionRead {
  return {
    id: "new-connection",
    owner_id: "user-1",
    ownership_mode: "user",
    provider_key: "google",
    name: "new",
    display_name: "New Google",
    status: "ready",
    health: "healthy",
    granted_scopes: [GOOGLE_SEND],
    executing_identity: { identity: "user_delegated" },
    allow_non_interactive: false,
    has_credentials: true,
    health_checked_at: null,
    created_at: "2026-11-10T00:00:00Z",
    updated_at: "2026-11-10T00:00:00Z",
    ...overrides,
  };
}

const restrictedGoogle: RestrictedIntegrationProviderRead = {
  provider_id: "google",
  display_name: "Google Workspace",
  icon: "Google",
  reason: "organization_policy",
};

let mockCreatedConnection = connection();

function Picker({
  id = "canvas-connection",
  onChange,
  ...props
}: Record<string, unknown> & { id?: string; onChange: jest.Mock }) {
  const [value, setValue] = useState((props.value as string | undefined) ?? "");
  return (
    <ConnectionRefComponent
      id={id}
      editNode={false}
      disabled={false}
      provider="google"
      requiredScopes={[GOOGLE_SEND]}
      {...props}
      value={value}
      handleOnNewValue={(update) => {
        onChange(update);
        setValue(update.value);
      }}
    />
  );
}

function newClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

function renderPicker(props: Record<string, unknown> = {}) {
  const handleOnNewValue = jest.fn();
  const client = newClient();
  const result = render(
    <QueryClientProvider client={client}>
      <Picker {...props} onChange={handleOnNewValue} />
    </QueryClientProvider>,
  );
  return { ...result, client, handleOnNewValue };
}

/** The Add connection button inside the picker's dropdown. */
const popoverAdd = () => screen.getByTestId("add-connection-canvas-connection");
const inlineAdd = () =>
  screen.queryByTestId("add-connection-inline-canvas-connection");

async function openCreation(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("combobox"));
  await waitFor(() => expect(popoverAdd()).toBeEnabled());
  await user.click(popoverAdd());
  return screen.findByRole("dialog", { name: "Add connection" });
}

/**
 * Let the picker's frame callback run. The dialog's own focus return lands
 * first, on a timer; the picker then moves focus to its final target in the
 * next frame, so a focus assertion means something only after that frame.
 */
async function afterNextFrame() {
  await act(
    () =>
      new Promise<void>((resolve) => requestAnimationFrame(() => resolve())),
  );
}

/** Open the dropdown and wait until the catalog says the provider is usable. */
async function waitForCatalog(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("combobox"));
  await waitFor(() => expect(popoverAdd()).toBeEnabled());
  await user.keyboard("{Escape}");
}

describe("canvas connection creation", () => {
  beforeAll(() => {
    Element.prototype.scrollIntoView = jest.fn();
  });

  beforeEach(() => {
    jest.clearAllMocks();
    useAuthStore.setState({
      userData: { id: "user-1", is_superuser: false } as never,
    });
    useAlertStore.setState({ errorData: { title: "", list: [] } });
    useFlowsManagerStore.setState({ currentFlowId: FLOW_ID });
    useFlowStore.setState({ currentFlow: undefined });
    mockCreatedConnection = connection();
    mockListConnections.mockResolvedValue([]);
    mockListIntegrations.mockResolvedValue({
      providers: [google],
      restricted_providers: [],
      deployment_context: "hosted",
    });
  });

  it("offers Add connection when the provider has no connections", async () => {
    const user = userEvent.setup();
    renderPicker();

    const dialog = await openCreation(user);

    expect(within(dialog).getByText("google")).toBeVisible();
    expect(within(dialog).getByText("hosted")).toBeVisible();
    expect(within(dialog).getByTestId("dialog-flow-scope")).toHaveTextContent(
      FLOW_ID,
    );
    expect(
      within(dialog).queryByText("Instance sharing available"),
    ).not.toBeInTheDocument();
  });

  it("reads availability for the open flow before the picker is opened", async () => {
    const { client } = renderPicker();

    await waitFor(() =>
      expect(mockListIntegrations).toHaveBeenCalledWith({
        flowId: FLOW_ID,
        projectId: undefined,
      }),
    );
    expect(screen.getByRole("combobox")).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    // The sidebar reads the same key, so the canvas and the palette share
    // one answer and one request.
    await waitFor(() =>
      expect(
        client.getQueryData(
          connectionsKeys.integrations(undefined, false, { flowId: FLOW_ID }),
        ),
      ).toBeDefined(),
    );
  });

  it("reads the catalog once for every connection field on the flow", async () => {
    const client = newClient();
    render(
      <QueryClientProvider client={client}>
        <Picker id="first" onChange={jest.fn()} />
        <Picker id="second" onChange={jest.fn()} />
      </QueryClientProvider>,
    );

    expect(
      await screen.findByTestId("add-connection-inline-first"),
    ).toBeVisible();
    expect(screen.getByTestId("add-connection-inline-second")).toBeVisible();
    expect(mockListIntegrations).toHaveBeenCalledTimes(1);
  });

  it("names the provider by its display name when it has no connections", async () => {
    const user = userEvent.setup();
    renderPicker();

    await user.click(screen.getByRole("combobox"));

    expect(await screen.findByText("No Google connections yet.")).toBeVisible();
  });

  it("names the provider by its display name in the closed picker", async () => {
    renderPicker();

    await waitFor(() =>
      expect(screen.getByRole("combobox")).toHaveAccessibleName(
        "Select a Google connection",
      ),
    );
    expect(screen.getByRole("combobox")).toHaveTextContent(
      "Select a Google connection",
    );
  });

  describe("inline Add connection", () => {
    it("opens the dialog from under an empty field without the dropdown", async () => {
      const user = userEvent.setup();
      renderPicker();

      const add = await screen.findByTestId(
        "add-connection-inline-canvas-connection",
      );
      expect(add).toHaveAccessibleName("Add connection");
      await user.click(add);

      expect(
        await screen.findByRole("dialog", { name: "Add connection" }),
      ).toBeVisible();
      // The modal hides the canvas from the accessibility tree.
      expect(screen.getByTestId("canvas-connection")).toHaveAttribute(
        "aria-expanded",
        "false",
      );
      await user.click(screen.getByRole("button", { name: "Cancel" }));
      await waitFor(() => expect(inlineAdd()).toHaveFocus());
      await afterNextFrame();
      expect(inlineAdd()).toHaveFocus();
    });

    it("selects the new connection and returns focus to the picker", async () => {
      const user = userEvent.setup();
      const { handleOnNewValue } = renderPicker();
      await user.click(
        await screen.findByTestId("add-connection-inline-canvas-connection"),
      );

      await user.click(
        await screen.findByRole("button", { name: "Finish authorization" }),
      );

      expect(handleOnNewValue).toHaveBeenCalledWith({ value: "google/new" });
      expect(inlineAdd()).not.toBeInTheDocument();
      await waitFor(() => expect(screen.getByRole("combobox")).toHaveFocus());
      await afterNextFrame();
      expect(screen.getByRole("combobox")).toHaveFocus();
    });

    it("is offered when the only connection cannot run the action", async () => {
      mockListConnections.mockResolvedValue([
        connection({ id: "old", name: "old", status: "expired" }),
      ]);
      renderPicker({ value: "google/old" });

      expect(
        await screen.findByTestId("add-connection-inline-canvas-connection"),
      ).toBeEnabled();
    });

    it("stays out of the way once a usable connection exists", async () => {
      const user = userEvent.setup();
      mockListConnections.mockResolvedValue([
        connection({ id: "work", name: "work" }),
      ]);
      renderPicker();

      await waitForCatalog(user);

      expect(inlineAdd()).not.toBeInTheDocument();
    });

    it("waits for the connection list before offering creation", async () => {
      const user = userEvent.setup();
      mockListConnections.mockReturnValue(new Promise(() => {}));
      renderPicker();

      await waitForCatalog(user);

      expect(inlineAdd()).not.toBeInTheDocument();
    });

    it("is offered on the builder's own flow when the field needs the owner's connection", async () => {
      useFlowStore.setState({ currentFlow: { user_id: "user-1" } as never });
      renderPicker({ ownershipMode: "user" });

      expect(
        await screen.findByTestId("add-connection-inline-canvas-connection"),
      ).toBeEnabled();
    });

    it("is not offered on another builder's flow when the field needs the owner's connection", async () => {
      const user = userEvent.setup();
      useFlowStore.setState({ currentFlow: { user_id: "owner-2" } as never });
      renderPicker({ ownershipMode: "user" });

      await user.click(screen.getByRole("combobox"));
      expect(
        await screen.findByText("No Google connections yet."),
      ).toBeVisible();
      await waitFor(() => expect(popoverAdd()).toBeEnabled());

      // A connection this builder creates is theirs, never the owner's.
      expect(inlineAdd()).not.toBeInTheDocument();
    });

    it("is not offered for an instance connection to a builder who cannot share one", async () => {
      const user = userEvent.setup();
      renderPicker({ ownershipMode: "instance" });

      await user.click(screen.getByRole("combobox"));
      expect(
        await screen.findByText("No Google connections yet."),
      ).toBeVisible();
      await waitFor(() => expect(popoverAdd()).toBeEnabled());

      expect(inlineAdd()).not.toBeInTheDocument();
    });

    it("is offered for an instance connection to a superuser", async () => {
      useAuthStore.setState({
        userData: { id: "user-1", is_superuser: true } as never,
      });
      renderPicker({ ownershipMode: "instance" });

      expect(
        await screen.findByTestId("add-connection-inline-canvas-connection"),
      ).toBeEnabled();
    });

    it("is not offered while provider availability is loading", async () => {
      const user = userEvent.setup();
      mockListIntegrations.mockReturnValue(new Promise(() => {}));
      renderPicker();

      // The connection list has loaded empty; only the catalog is pending,
      // so the provider is still named by its id.
      await user.click(screen.getByRole("combobox"));
      expect(
        await screen.findByText("No google connections yet."),
      ).toBeVisible();

      expect(inlineAdd()).not.toBeInTheDocument();
    });
  });

  describe("a provider the organization turned off", () => {
    beforeEach(() => {
      mockListIntegrations.mockResolvedValue({
        providers: [],
        restricted_providers: [restrictedGoogle],
        deployment_context: "hosted",
      });
    });

    it("explains the restriction under the field and describes the picker with it", async () => {
      renderPicker();

      const note = await screen.findByTestId(
        "connection-restricted-canvas-connection",
      );
      expect(note).toHaveTextContent(RESTRICTED_TEXT);
      expect(screen.getByRole("combobox")).toHaveAccessibleDescription(
        RESTRICTED_TEXT,
      );
      expect(inlineAdd()).not.toBeInTheDocument();
    });

    it("keeps Add connection disabled in the dropdown and says why", async () => {
      const user = userEvent.setup();
      renderPicker();
      await screen.findByTestId("connection-restricted-canvas-connection");

      await user.click(screen.getByRole("combobox"));

      expect(popoverAdd()).toBeDisabled();
      expect(screen.getAllByText(RESTRICTED_TEXT)).toHaveLength(2);
      expect(
        screen.getByText("No Google Workspace connections yet."),
      ).toBeVisible();
    });
  });

  it("selects the authorized handle and immediately lists the new connection", async () => {
    const user = userEvent.setup();
    const { handleOnNewValue } = renderPicker();
    await openCreation(user);

    await user.click(
      screen.getByRole("button", { name: "Finish authorization" }),
    );

    expect(handleOnNewValue).toHaveBeenCalledWith({ value: "google/new" });
    expect(screen.getByRole("combobox")).toHaveTextContent("google/new");
    expect(screen.getByRole("combobox")).not.toHaveTextContent("not found");
    await user.click(screen.getByRole("combobox"));
    expect(
      await screen.findByTestId("connection-option-google/new"),
    ).toBeVisible();
  });

  it("preserves the selected handle when creation is canceled", async () => {
    const user = userEvent.setup();
    mockListConnections.mockResolvedValue([
      connection({ id: "existing", name: "work" }),
    ]);
    const { handleOnNewValue } = renderPicker({ value: "google/work" });
    await openCreation(user);

    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(handleOnNewValue).not.toHaveBeenCalled();
    expect(screen.getByRole("combobox")).toHaveTextContent("google/work");
    await waitFor(() => expect(screen.getByRole("combobox")).toHaveFocus());
  });

  it("does not offer blocked providers even when a stale component remains", async () => {
    const user = userEvent.setup();
    // A server that predates the restricted list cannot say why.
    mockListIntegrations.mockResolvedValue({ providers: [] });
    renderPicker();

    await user.click(screen.getByRole("combobox"));

    expect(
      await screen.findByText(
        "This integration is unavailable. An administrator controls which providers and actions can be used.",
      ),
    ).toBeVisible();
    expect(popoverAdd()).toBeDisabled();
    expect(inlineAdd()).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("connection-restricted-canvas-connection"),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("combobox")).not.toHaveAttribute(
      "aria-describedby",
    );
  });

  it("does not open creation while provider availability is loading", async () => {
    const user = userEvent.setup();
    mockListIntegrations.mockReturnValue(new Promise(() => {}));
    renderPicker();

    await user.click(screen.getByRole("combobox"));

    expect(popoverAdd()).toBeDisabled();
  });

  it("explains a failed provider lookup and refresh retries it", async () => {
    const user = userEvent.setup();
    mockListIntegrations.mockRejectedValue(new Error("network unavailable"));
    renderPicker();
    await user.click(screen.getByRole("combobox"));

    expect(
      await screen.findByText(
        "Could not load integration availability. Refresh to try again.",
        {},
        { timeout: 4000 },
      ),
    ).toBeVisible();
    expect(popoverAdd()).toBeDisabled();
    expect(inlineAdd()).not.toBeInTheDocument();
    mockListIntegrations.mockResolvedValue({ providers: [google] });
    await user.click(screen.getByRole("button", { name: "Refresh" }));

    await waitFor(() => expect(popoverAdd()).toBeEnabled());
  });

  it.each([
    { status: "pending" as const },
    { granted_scopes: [] },
    { executing_identity: { identity: "bot" as const } },
    { ownership_mode: "instance" as const, owner_id: null },
  ])(
    "preserves the selection when an authorized row does not meet node requirements %j",
    async (overrides) => {
      const user = userEvent.setup();
      mockCreatedConnection = connection(overrides);
      const { handleOnNewValue } = renderPicker({
        value: "google/work",
        identityKind: "user",
        ownershipMode: "user",
      });
      await openCreation(user);

      await user.click(
        screen.getByRole("button", { name: "Finish authorization" }),
      );

      expect(handleOnNewValue).not.toHaveBeenCalled();
      expect(screen.getByRole("combobox")).toHaveTextContent("google/work");
      expect(useAlertStore.getState().errorData.title).toBe(
        "The connection was created, but it cannot be used by this component.",
      );
    },
  );

  it("supports opening creation from the keyboard and restores focus after Escape", async () => {
    const user = userEvent.setup();
    renderPicker();
    screen.getByRole("combobox").focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(popoverAdd()).toBeEnabled());
    popoverAdd().focus();
    await user.keyboard("{Enter}");
    expect(
      await screen.findByRole("dialog", { name: "Add connection" }),
    ).toBeVisible();

    await user.keyboard("{Escape}");

    await waitFor(() => expect(screen.getByRole("combobox")).toHaveFocus());
  });

  it("does not request provider availability for a disabled node", () => {
    renderPicker({ disabled: true });

    expect(screen.getByRole("combobox")).toBeDisabled();
    expect(mockListIntegrations).not.toHaveBeenCalled();
    expect(inlineAdd()).not.toBeInTheDocument();
  });
});
