import type { FlowType } from "@/types/flow";
import {
  clearAllConflictDrafts,
  clearConflictDraft,
  readConflictDraft,
  restoreDraftSecrets,
  saveConflictDraft,
} from "../conflict-draft";

const flow = (
  id: string,
  fields: Record<
    string,
    {
      value: unknown;
      password?: boolean;
      load_from_db?: boolean;
      type?: string;
    }
  > = {},
  groupedFlow?: FlowType,
): FlowType =>
  ({
    id,
    name: "probe",
    description: "",
    data: {
      nodes: [
        {
          id: "n1",
          type: "genericNode",
          position: { x: 0, y: 0 },
          data: {
            id: "n1",
            type: "Component",
            node: {
              display_name: "Node",
              description: "",
              documentation: "",
              flow: groupedFlow,
              template: Object.fromEntries(
                Object.entries(fields).map(([name, spec]) => [
                  name,
                  {
                    type: "str",
                    required: false,
                    list: false,
                    show: true,
                    readonly: false,
                    ...spec,
                  },
                ]),
              ),
            },
          },
        },
      ],
      edges: [],
      viewport: { x: 0, y: 0, zoom: 1 },
    },
  }) as unknown as FlowType;

describe("conflict drafts", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("should give back the work it was handed", () => {
    expect(saveConflictDraft("user-1", flow("flow-1"), "token-a")).toBe(true);

    const draft = readConflictDraft("user-1", "flow-1");

    expect(draft?.flowId).toBe("flow-1");
    expect(draft?.versionToken).toBe("token-a");
    expect(draft?.data?.nodes).toHaveLength(1);
  });

  it("should never hand one person's work to another", () => {
    saveConflictDraft("user-1", flow("flow-1"), "token-a");

    expect(readConflictDraft("user-2", "flow-1")).toBeNull();
  });

  it("should keep drafts of different flows apart", () => {
    saveConflictDraft("user-1", flow("flow-1"), "token-a");
    saveConflictDraft("user-1", flow("flow-2"), "token-b");

    expect(readConflictDraft("user-1", "flow-1")?.versionToken).toBe("token-a");
    expect(readConflictDraft("user-1", "flow-2")?.versionToken).toBe("token-b");
  });

  it.each(["sk-test-key", "aa0011aa0011", "TEST_KEY_123"])(
    "should clear a literal API key from storage (%s)",
    (value) => {
      const editedFlow = flow("flow-1", {
        api_key: { value, password: true, load_from_db: false },
      });

      expect(saveConflictDraft("user-1", editedFlow, "token-a")).toBe(true);

      const stored = localStorage.getItem("lf_draft_user-1_flow-1")!;
      expect(stored).not.toContain(value);
      expect(JSON.parse(stored)).toMatchObject({
        data: {
          nodes: [{ data: { node: { template: { api_key: { value: "" } } } } }],
        },
        secretsCleared: true,
      });
      expect(editedFlow.data?.nodes[0].data.node?.template.api_key.value).toBe(
        value,
      );
    },
  );

  it("should not claim secrets were cleared when there were none", () => {
    const editedFlow = flow("flow-1", {
      options: { value: { greeting: "hi" } },
      api_key: { value: "", password: true },
    });

    saveConflictDraft("user-1", editedFlow, "t");

    expect(readConflictDraft("user-1", "flow-1")?.secretsCleared).toBe(false);
  });

  it("should keep the graph the work was built on, scrubbed like the work", () => {
    saveConflictDraft(
      "user-1",
      flow("flow-1", { note: { value: "mine" } }),
      "token-a",
      flow("flow-1", { api_key: { value: "baselineKey123", password: true } })
        .data,
    );

    const draft = readConflictDraft("user-1", "flow-1");
    const template = (
      draft?.baseData?.nodes[0] as unknown as {
        data: { node: { template: Record<string, { value: unknown }> } };
      }
    ).data.node.template;
    expect(template.api_key.value).toBe("");
    expect(localStorage.getItem("lf_draft_user-1_flow-1")).not.toContain(
      "baselineKey123",
    );
  });

  it("should scrub a draft saved by an older client before offering it back", () => {
    const storageKey = "lf_draft_user-1_flow-1";
    const data = flow("flow-1", {
      api_key: { value: "oldDraftKey123", password: true },
      cleared_key: { value: "", password: true },
      note: { value: "keep this edit" },
    }).data;
    const baseData = flow("flow-1", {
      api_key: { value: "oldBaselineKey123", password: true },
    }).data;
    localStorage.setItem(
      storageKey,
      JSON.stringify({
        userId: "user-1",
        flowId: "flow-1",
        versionToken: "token-a",
        data,
        baseData,
        secretsCleared: false,
      }),
    );

    const draft = readConflictDraft("user-1", "flow-1");

    expect(draft?.versionToken).toBe("token-a");
    expect(draft?.secretsCleared).toBe(true);
    const stored = localStorage.getItem(storageKey)!;
    expect(JSON.parse(stored)).toEqual(draft);
    expect(stored).not.toContain("oldDraftKey123");
    expect(stored).not.toContain("oldBaselineKey123");
    expect(stored).toContain("keep this edit");

    const rereadDraft = readConflictDraft("user-1", "flow-1");
    if (!rereadDraft) throw new Error("Expected the repaired draft");
    const saved = flow("flow-1", {
      api_key: { value: "saved-key", password: true },
      cleared_key: { value: "saved-cleared-key", password: true },
    });

    const restored = restoreDraftSecrets(rereadDraft, saved);

    expect(restored.data?.nodes[0].data.node?.template.api_key.value).toBe(
      "saved-key",
    );
    expect(restored.data?.nodes[0].data.node?.template.cleared_key.value).toBe(
      "",
    );
    expect(restored.baseData?.nodes[0].data.node?.template.api_key.value).toBe(
      "saved-key",
    );
  });

  it("should recover a nested saved key while honoring a deliberate empty field", () => {
    const savedGroup = flow("group-1", {
      api_key: { value: "saved-nested-key", password: true },
      token: { value: "saved-token", password: true },
    });
    const saved = flow("flow-1", {}, savedGroup);
    const editedGroup = flow("group-1", {
      api_key: { value: "saved-nested-key", password: true },
      token: { value: "", password: true },
    });
    saveConflictDraft(
      "user-1",
      flow("flow-1", {}, editedGroup),
      "t",
      saved.data,
    );
    const draft = readConflictDraft("user-1", "flow-1");
    if (!draft) throw new Error("Expected the saved draft");

    const restored = restoreDraftSecrets(draft, saved);
    const nestedTemplate = (data: FlowType["data"] | undefined) => {
      const node = data?.nodes[0];
      return node?.type === "genericNode"
        ? node.data.node.flow?.data?.nodes[0].data.node.template
        : undefined;
    };

    expect(nestedTemplate(restored.data)?.api_key.value).toBe(
      "saved-nested-key",
    );
    expect(nestedTemplate(restored.data)?.token.value).toBe("");
    expect(nestedTemplate(restored.baseData)?.token.value).toBe("saved-token");
    expect(nestedTemplate(draft.data)?.api_key.value).toBe("");
  });

  it("should clear literal keys inside grouped components", () => {
    const group = flow("group-1", {
      api_key: { value: "nestedKey123", password: true },
    });
    const editedFlow = flow("flow-1", {}, group);

    saveConflictDraft("user-1", editedFlow, "token-a");

    expect(localStorage.getItem("lf_draft_user-1_flow-1")).not.toContain(
      "nestedKey123",
    );
    expect(readConflictDraft("user-1", "flow-1")?.secretsCleared).toBe(true);
  });

  it("should scrub authentication data from an MCP server configuration", () => {
    const editedFlow = flow("flow-1", {
      mcp_server: {
        value: {
          name: "example",
          config: {
            url: "https://draft-user:draft-password@example.com/mcp?tenant=blue&%41PI_KEY=draft-key&api_key=second-draft-key&accessToken=draft-token#draft-fragment", // pragma: allowlist secret
            headers: { Authorization: "Bearer mcpTestToken123" },
          },
        },
      },
    });

    saveConflictDraft("user-1", editedFlow, "token-a");

    const stored = localStorage.getItem("lf_draft_user-1_flow-1")!;
    expect(stored).not.toContain("mcpTestToken123");
    expect(stored).not.toMatch(/draft-(user|password|key|token|fragment)/);
    const draft = readConflictDraft("user-1", "flow-1");
    expect(draft?.data?.nodes[0].data.node?.template.mcp_server.value).toEqual({
      name: "example",
      config: { url: "https://example.com/mcp?tenant=blue", headers: {} },
    });
    expect(draft?.secretsCleared).toBe(true);
  });

  it("should preserve clean stdio launch arguments", () => {
    const value = {
      name: "example",
      config: { command: "node", args: ["/opt/mcp/server.js", "--verbose"] },
    };
    const editedFlow = flow("flow-1", { mcp_server: { value } });

    expect(saveConflictDraft("user-1", editedFlow, "token-a")).toBe(true);

    const draft = readConflictDraft("user-1", "flow-1");
    expect(draft?.data?.nodes[0].data.node?.template.mcp_server.value).toEqual(
      value,
    );
    expect(draft?.secretsCleared).toBe(false);
  });

  it("should repair MCP credentials in the saved draft and its baseline", () => {
    const storageKey = "lf_draft_user-1_flow-1";
    const data = flow("flow-1", {
      mcp_server: {
        value: {
          name: "example",
          config: {
            command: "uvx",
            args: [
              "mcp-proxy",
              "--headers",
              "x-api-key",
              "old-header-value",
              "--client-secret=old-client-value",
              "--access-token",
              "old-token-value",
              "--header",
              "Authorization: Bearer old-bearer-value",
              "API_KEY=old-assignment-value",
              "https://example.com/mcp?token=old-url-value&tenant=blue",
              "--sse-url=https://example.com/sse?signature=old-signature-value",
            ],
            env: { API_KEY: "old-env-value" }, // pragma: allowlist secret
          },
        },
      },
    }).data;
    const baseData = flow("flow-1", {
      mcp_server: {
        value: {
          name: "example",
          config: { url: "https://[bad-host]?api_key=old-baseline-value" },
        },
      },
    }).data;
    localStorage.setItem(
      storageKey,
      JSON.stringify({
        userId: "user-1",
        flowId: "flow-1",
        versionToken: "token-a",
        data,
        baseData,
        secretsCleared: false,
      }),
    );

    const draft = readConflictDraft("user-1", "flow-1");

    const stored = localStorage.getItem(storageKey)!;
    expect(stored).not.toMatch(
      /old-(header|client|token|bearer|assignment|url|signature|env|baseline)-value/,
    );
    expect(JSON.parse(stored)).toEqual(draft);
    expect(draft?.secretsCleared).toBe(true);
    expect(draft?.data?.nodes[0].data.node?.template.mcp_server.value).toEqual({
      name: "example",
      config: {
        command: "uvx",
        args: [
          "mcp-proxy",
          "--headers",
          "x-api-key",
          "",
          "--client-secret=",
          "--access-token",
          "",
          "--header",
          "",
          "API_KEY=",
          "https://example.com/mcp?tenant=blue",
          "--sse-url=https://example.com/sse",
        ],
        env: {},
      },
    });
    expect(
      draft?.baseData?.nodes[0].data.node?.template.mcp_server.value,
    ).toEqual({
      name: "example",
      config: { url: "" },
    });
    expect(readConflictDraft("user-1", "flow-1")).toEqual(draft);
  });

  it("should forget a draft once it is cleared", () => {
    saveConflictDraft("user-1", flow("flow-1"), "token-a");

    clearConflictDraft("user-1", "flow-1");

    expect(readConflictDraft("user-1", "flow-1")).toBeNull();
  });

  it("should clear every draft on the browser at logout", () => {
    saveConflictDraft("user-1", flow("flow-1"), "a");
    saveConflictDraft("user-2", flow("flow-2"), "b");
    localStorage.setItem("unrelated_key", "keep me");

    clearAllConflictDrafts();

    expect(readConflictDraft("user-1", "flow-1")).toBeNull();
    expect(readConflictDraft("user-2", "flow-2")).toBeNull();
    expect(localStorage.getItem("unrelated_key")).toBe("keep me");
  });

  it("should return nothing rather than throw on corrupt storage", () => {
    localStorage.setItem("lf_draft_user-1_flow-1", "{not json");

    expect(() => readConflictDraft("user-1", "flow-1")).not.toThrow();
    expect(readConflictDraft("user-1", "flow-1")).toBeNull();
  });

  it("should refuse a draft too large to store instead of throwing", () => {
    const huge = flow("flow-1", { text: { value: "x".repeat(3_000_000) } });

    expect(saveConflictDraft("user-1", huge, "token-a")).toBe(false);
    expect(readConflictDraft("user-1", "flow-1")).toBeNull();
  });

  it("should do nothing without a signed-in user", () => {
    expect(saveConflictDraft(null, flow("flow-1"), "token-a")).toBe(false);
    expect(readConflictDraft(null, "flow-1")).toBeNull();
  });

  it("should survive a storage backend that throws", () => {
    const setItem = jest
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new Error("quota exceeded");
      });

    expect(saveConflictDraft("user-1", flow("flow-1"), "token-a")).toBe(false);

    setItem.mockRestore();
  });
});

describe("reporting what the scrubber actually removed", () => {
  it("should not claim a clear when the scrubber preserved a variable reference", () => {
    saveConflictDraft(
      "user-1",
      flow("flow-1", {
        api_key: {
          value: "MY_GLOBAL_KEY",
          password: true,
          load_from_db: true,
        },
      }),
      "token-a",
    );

    const draft = readConflictDraft("user-1", "flow-1");
    expect(draft?.data?.nodes[0].data.node?.template.api_key).toMatchObject({
      value: "MY_GLOBAL_KEY",
      load_from_db: true,
    });
    expect(draft?.secretsCleared).toBe(false);
  });

  it("should still report a clear when a real secret was removed", () => {
    saveConflictDraft(
      "user-1",
      flow("flow-1", { token: { value: "sk-live-abc123", password: true } }),
      "token-a",
    );

    const draft = readConflictDraft("user-1", "flow-1");
    expect(draft?.secretsCleared).toBe(true);
    expect(JSON.stringify(localStorage)).not.toContain("sk-live-abc123");
  });

  it("should not store a SecretStr value that lacks the password flag", () => {
    saveConflictDraft(
      "user-1",
      flow("flow-1", {
        token: { value: "plain-secret-value", type: "SecretStr" },
      }),
      "token-a",
    );

    expect(JSON.stringify(localStorage)).not.toContain("plain-secret-value");
    expect(readConflictDraft("user-1", "flow-1")?.secretsCleared).toBe(true);
  });

  it("should keep a SecretStr field that only names a global variable", () => {
    saveConflictDraft(
      "user-1",
      flow("flow-1", {
        token: {
          value: "MY_GLOBAL_TOKEN",
          type: "SecretStr",
          load_from_db: true,
        },
      }),
      "token-a",
    );

    const draft = readConflictDraft("user-1", "flow-1");
    expect(JSON.stringify(localStorage)).toContain("MY_GLOBAL_TOKEN");
    expect(draft?.secretsCleared).toBe(false);
  });
});
