import type { AvailableIntegrationProvider } from "@/controllers/API/queries/connections/use-integration-availability";
import type { APIClassType } from "@/types/api";
import { getConnectionHint } from "../get-connection-hint";

const component = (
  template: Record<string, unknown>,
  extra: Record<string, unknown> = {},
): APIClassType =>
  ({
    display_name: "Send Message",
    description: "",
    documentation: "",
    template,
    ...extra,
  }) as unknown as APIClassType;

// The server stamps every trigger, core or provider, with its kind.
const trigger = (template: Record<string, unknown>): APIClassType =>
  component(template, {
    display_name: "On Message",
    metadata: { trigger_kind: "slack.message" },
  });

const connectionField = (
  provider: string,
  required = true,
): Record<string, unknown> => ({
  type: "connection_ref",
  required,
  provider,
  show: true,
});

const availability = (
  ...providers: Array<[string, string, number]>
): ReadonlyMap<string, AvailableIntegrationProvider> =>
  new Map(
    providers.map(([providerId, displayName, connectionCount]) => [
      providerId,
      { providerId, displayName, icon: null, connectionCount },
    ]),
  );

describe("getConnectionHint", () => {
  it("asks for a connection when the builder has none for the provider", () => {
    expect(
      getConnectionHint(
        component({ connection: connectionField("slack") }),
        availability(["slack", "Slack", 0]),
      ),
    ).toEqual({
      kind: "needs_connection",
      providerId: "slack",
      providerName: "Slack",
    });
  });

  it("says nothing once the builder has a connection", () => {
    expect(
      getConnectionHint(
        component({ connection: connectionField("slack") }),
        availability(["slack", "Slack", 1]),
      ),
    ).toBeNull();
  });

  it("ignores an optional connection field on a non-trigger, which pasted credentials can satisfy", () => {
    expect(
      getConnectionHint(
        component({ connection: connectionField("google", false) }),
        availability(["google", "Google", 0]),
      ),
    ).toBeNull();
  });

  it("asks a trigger for a connection even though its field is optional", () => {
    // Provider triggers keep the field optional so the flow can run by hand,
    // but they cannot be armed until a connection is chosen.
    expect(
      getConnectionHint(
        trigger({ connection: connectionField("slack", false) }),
        availability(["slack", "Slack", 0]),
      ),
    ).toEqual({
      kind: "needs_connection",
      providerId: "slack",
      providerName: "Slack",
    });
  });

  it("says nothing to a trigger once the builder has a connection", () => {
    expect(
      getConnectionHint(
        trigger({ connection: connectionField("slack", false) }),
        availability(["slack", "Slack", 2]),
      ),
    ).toBeNull();
  });

  it("gives a core trigger with no connection field no hint", () => {
    expect(
      getConnectionHint(
        trigger({ cron: { type: "str", required: true } }),
        availability(["slack", "Slack", 0]),
      ),
    ).toBeNull();
  });

  it("does not guess for a trigger whose provider is unknown to the catalog", () => {
    expect(
      getConnectionHint(
        trigger({ connection: connectionField("jira", false) }),
        availability(["slack", "Slack", 0]),
      ),
    ).toBeNull();
  });

  it("does not guess when the provider is unknown to the catalog", () => {
    // A bundle without a manifest, a catalog still loading or failed, and a
    // provider an administrator turned off all look like this.
    expect(
      getConnectionHint(
        component({ connection: connectionField("servicenow") }),
        availability(["slack", "Slack", 0]),
      ),
    ).toBeNull();
    expect(
      getConnectionHint(
        component({ connection: connectionField("slack") }),
        new Map(),
      ),
    ).toBeNull();
  });

  it("ignores a component without a connection field", () => {
    expect(
      getConnectionHint(
        component({
          text: { type: "str", required: true },
          code: { type: "code", value: "" },
        }),
        availability(["slack", "Slack", 0]),
      ),
    ).toBeNull();
    expect(
      getConnectionHint(undefined, availability(["slack", "Slack", 0])),
    ).toBeNull();
  });

  it("ignores a connection field that names no provider", () => {
    expect(
      getConnectionHint(
        component({ connection: { type: "connection_ref", required: true } }),
        availability(["slack", "Slack", 0]),
      ),
    ).toBeNull();
  });

  it("names the provider that still needs a connection", () => {
    expect(
      getConnectionHint(
        component({
          source: connectionField("google"),
          target: connectionField("slack"),
        }),
        availability(["google", "Google", 3], ["slack", "Slack", 0]),
      ),
    ).toMatchObject({ providerId: "slack", providerName: "Slack" });
  });
});
