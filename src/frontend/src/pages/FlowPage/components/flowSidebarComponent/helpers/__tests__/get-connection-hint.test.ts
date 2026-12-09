import type { AvailableIntegrationProvider } from "@/controllers/API/queries/connections/use-integration-availability";
import type { APIClassType } from "@/types/api";
import { getConnectionHint } from "../get-connection-hint";

const component = (template: Record<string, unknown>): APIClassType =>
  ({
    display_name: "Send Message",
    description: "",
    documentation: "",
    template,
  }) as unknown as APIClassType;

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

  it("ignores an optional connection field, which pasted credentials can satisfy", () => {
    expect(
      getConnectionHint(
        component({ connection: connectionField("google", false) }),
        availability(["google", "Google", 0]),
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
