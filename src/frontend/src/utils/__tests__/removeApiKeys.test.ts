import type { APIClassType, InputFieldType } from "@/types/api";
import type { FlowType } from "@/types/flow";
import { removeApiKeys } from "../reactflowUtils";

describe("removeApiKeys", () => {
  function makeFlow(template: Record<string, Partial<InputFieldType>>) {
    return {
      data: {
        nodes: [
          {
            type: "genericNode",
            data: {
              node: {
                template,
              },
            },
          },
        ],
        edges: [],
      },
    } as unknown as FlowType;
  }

  it("preserves api_key when it is a selected global variable", () => {
    const flow = makeFlow({
      api_key: {
        name: "api_key",
        value: "OPENAI_API_KEY",
        password: true,
        load_from_db: true,
      },
      openai_api_key: {
        name: "openai_api_key",
        value: "sk-test-123",
        password: true,
        load_from_db: false,
      },
    });

    const result = removeApiKeys(flow);
    const template = result.data!.nodes[0].data.node!.template;

    expect(template.api_key.value).toBe("OPENAI_API_KEY");
    expect(template.api_key.load_from_db).toBe(true);

    expect(template.openai_api_key.value).toBe("");
    expect(template.openai_api_key.load_from_db).toBe(false);
  });

  it.each([
    { value: "example-credential-42", load_from_db: false },
    { value: "exampleCredential42", load_from_db: false },
    { value: "EXAMPLE_CREDENTIAL" },
  ])("clears a literal api_key ($value)", (field) => {
    const flow = makeFlow({
      api_key: {
        name: "api_key",
        password: true,
        ...field,
      },
    });

    const result = removeApiKeys(flow);
    const template = result.data!.nodes[0].data.node!.template;

    expect(template.api_key.value).toBe("");
    expect(template.api_key.load_from_db).toBe(false);
  });

  it("preserves non-password fields", () => {
    const flow = makeFlow({
      regular_field: {
        name: "regular_field",
        value: "keep-me",
        password: false,
      },
    });

    const result = removeApiKeys(flow);
    const template = result.data!.nodes[0].data.node!.template;

    expect(template.regular_field.value).toBe("keep-me");
  });

  describe("tool_catalog rows", () => {
    const templates = {
      AstraDB: {
        template: {
          token: { password: true },
          api_key: { password: true },
          collection_name: { password: false },
          batch_size: {},
        },
      },
    } as unknown as Record<string, APIClassType>;

    function catalogFlow(rows: unknown[]) {
      return makeFlow({ tool_catalog: { name: "tool_catalog", value: rows } });
    }

    // "omitted" calls removeApiKeys without templates, as an old caller would.
    function exportedRows(
      flow: FlowType,
      types: Record<string, APIClassType> | "omitted" = templates,
    ) {
      const result =
        types === "omitted" ? removeApiKeys(flow) : removeApiKeys(flow, types);
      return result.data!.nodes[0].data.node!.template.tool_catalog.value;
    }

    const astraRow = (
      settings: Record<string, unknown>,
      settings_load_from_db: string[] = [],
      component_type = "AstraDB",
    ) => ({
      id: "row-1",
      component_type,
      label: "Astra DB",
      status: true,
      settings,
      settings_load_from_db,
      actions: [],
    });

    it("should clear a literal password setting when exporting without keys", () => {
      const flow = catalogFlow([
        astraRow({ token: "AstraCS:literal-token", collection_name: "docs" }),
      ]);

      const [row] = exportedRows(flow);

      expect(row.settings.token).toBe("");
      expect(JSON.stringify(row)).not.toContain("AstraCS:literal-token");
    });

    it("should clear a password setting other than api_key even when it names a global variable", () => {
      const flow = catalogFlow([astraRow({ token: "ASTRA_TOKEN" }, ["token"])]);

      const [row] = exportedRows(flow);

      expect(row.settings.token).toBe("");
      expect(row.settings_load_from_db).toEqual([]);
    });

    it("should keep an api_key that names a global variable", () => {
      const flow = catalogFlow([
        astraRow({ api_key: "OPENAI_API_KEY" }, ["api_key"]),
      ]);

      const [row] = exportedRows(flow);

      expect(row.settings.api_key).toBe("OPENAI_API_KEY");
      expect(row.settings_load_from_db).toEqual(["api_key"]);
    });

    it("should clear a literal api_key that is not a global variable", () => {
      const flow = catalogFlow([astraRow({ api_key: "sk-literal" })]);

      const [row] = exportedRows(flow);

      expect(row.settings.api_key).toBe("");
    });

    it("should keep non-secret settings and the rest of the row", () => {
      const flow = catalogFlow([
        astraRow({ token: "secret", collection_name: "docs", batch_size: 5 }),
      ]);

      const [row] = exportedRows(flow);

      expect(row.settings.collection_name).toBe("docs");
      expect(row.settings.batch_size).toBe(5);
      expect(row).toMatchObject({
        id: "row-1",
        label: "Astra DB",
        status: true,
      });
    });

    it.each([
      ["a component type that is not installed", "NoSuchComponent", templates],
      ["a prototype key as component type", "constructor", templates],
      ["no templates passed", "AstraDB", "omitted" as const],
    ])("should clear every string setting for %s", (_case, type, types) => {
      const flow = catalogFlow([
        astraRow(
          { secret_ish: "literal", var_ref: "MY_VAR", count: 3, on: true },
          ["var_ref"],
          type,
        ),
      ]);

      const [row] = exportedRows(flow, types);

      expect(row.settings).toEqual({
        secret_ish: "",
        var_ref: "",
        count: 3,
        on: true,
      });
      expect(row.settings_load_from_db).toEqual([]);
    });

    it("should clean every row of a large catalog", () => {
      const rows = Array.from({ length: 25 }, (_, i) => ({
        ...astraRow({ token: `literal-${i}`, collection_name: `c${i}` }),
        id: `row-${i}`,
      }));

      const exported = exportedRows(catalogFlow(rows));

      expect(exported).toHaveLength(25);
      for (const [i, row] of exported.entries()) {
        expect(row.settings).toEqual({ token: "", collection_name: `c${i}` });
      }
    });

    it("should leave malformed rows as they are", () => {
      const flow = catalogFlow([null, "row", { id: "no-settings" }]);

      expect(exportedRows(flow)).toEqual([null, "row", { id: "no-settings" }]);
    });

    it("should not change the original flow", () => {
      const flow = catalogFlow([astraRow({ token: "literal" })]);

      removeApiKeys(flow, templates);

      expect(
        flow.data!.nodes[0].data.node!.template.tool_catalog.value[0].settings
          .token,
      ).toBe("literal");
    });

    it("should leave a flow without tool_catalog unchanged", () => {
      const flow = makeFlow({
        input_value: { name: "input_value", value: "hello", password: false },
      });

      expect(removeApiKeys(flow, templates)).toEqual(flow);
    });
  });
});
