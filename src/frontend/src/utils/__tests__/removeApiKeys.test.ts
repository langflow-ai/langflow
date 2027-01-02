import type { InputFieldType } from "@/types/api";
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
});
