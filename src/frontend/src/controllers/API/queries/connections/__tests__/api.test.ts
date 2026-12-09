import { api } from "../../../api";
import { listIntegrations, renewConnectionToken } from "../api";

jest.mock("../../../api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../../helpers/constants", () => ({
  getURL: (key: string) => `/api/v1/${key.toLowerCase()}`,
}));

it("sends a manual token replacement to the existing connection", async () => {
  const payload = {
    credentials: {
      access_token: "replacement-installation",
      expires_at: "2030-06-01T12:00:00Z",
    },
    allow_non_interactive: false,
  };
  jest
    .mocked(api.post)
    .mockResolvedValue({ data: { id: "connection-id", status: "ready" } });

  await expect(renewConnectionToken("connection-id", payload)).resolves.toEqual(
    { id: "connection-id", status: "ready" },
  );
  expect(api.post).toHaveBeenCalledWith(
    "/api/v1/connections/connection-id/token",
    payload,
  );
});

describe("listIntegrations", () => {
  beforeEach(() => {
    jest.mocked(api.get).mockReset();
  });

  it("preserves deployment context so the Slack token method can be offered", async () => {
    jest.mocked(api.get).mockResolvedValue({
      data: { providers: [], deployment_context: "self_managed" },
    });

    await expect(listIntegrations()).resolves.toEqual({
      providers: [],
      restricted_providers: [],
      deployment_context: "self_managed",
    });
    expect(api.get).toHaveBeenCalledWith("/api/v1/integrations");
  });

  it("keeps the providers an administrator turned off", async () => {
    const jira = {
      provider_id: "jira",
      display_name: "Jira Cloud",
      icon: "Jira",
      reason: "organization_policy",
    };
    jest.mocked(api.get).mockResolvedValue({
      data: { providers: [], restricted_providers: [jira] },
    });

    await expect(listIntegrations()).resolves.toMatchObject({
      restricted_providers: [jira],
    });
  });

  it("reads an older server without the restricted list as none", async () => {
    jest.mocked(api.get).mockResolvedValue({ data: { providers: [] } });

    await expect(listIntegrations()).resolves.toMatchObject({
      restricted_providers: [],
    });
  });

  it("sends the flow scope so a scoped plugin ceiling answers for that flow", async () => {
    jest.mocked(api.get).mockResolvedValue({ data: { providers: [] } });

    await listIntegrations({ provider: "slack", flowId: "flow-1" });

    expect(api.get).toHaveBeenCalledWith(
      "/api/v1/integrations?provider=slack&flow_id=flow-1",
    );
  });

  it("sends the project scope when there is no flow", async () => {
    jest.mocked(api.get).mockResolvedValue({ data: { providers: [] } });

    await listIntegrations({ projectId: "project-1" });

    expect(api.get).toHaveBeenCalledWith(
      "/api/v1/integrations?project_id=project-1",
    );
  });
});
