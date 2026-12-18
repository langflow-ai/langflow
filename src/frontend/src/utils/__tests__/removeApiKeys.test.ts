import type { InputFieldType } from "@/types/api";
import type { FlowType } from "@/types/flow";
import { downloadNode, removeApiKeys } from "../reactflowUtils";
import {
  expectSecretsScrubbed,
  LITERAL_KEY,
  makeSecretFlow,
} from "./fixtures/secret-flow";

const mockCustomDownloadNodeJson = jest.fn();
jest.mock("@/customization/utils/custom-download-json", () => ({
  customDownloadNodeJson: (flow: FlowType) => mockCustomDownloadNodeJson(flow),
}));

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

  it("should_return_the_flow_when_it_has_no_data", () => {
    const flow = { id: "empty", data: null } as unknown as FlowType;

    expect(removeApiKeys(flow)).toEqual(flow);
  });

  it("should_skip_a_node_without_a_template", () => {
    const flow = makeSecretFlow();
    delete (flow.data!.nodes[0].data as { node?: unknown }).node;

    const result = removeApiKeys(flow);

    expect(result.data!.nodes[0].data.node).toBeUndefined();
    expect(result.data!.nodes[1].data.node!.template.api_key.value).toBe(
      "OPENAI_API_KEY",
    );
  });
});

describe("removeApiKeys in grouped components", () => {
  // A saved group keeps its inner flow at node.data.node.flow, and exposes
  // inner fields on its own template as `<field>_<inner node id>` proxies.
  const group = (id: string, innerFlow: unknown) => ({
    id,
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id,
      type: "GroupNode",
      node: {
        display_name: "Group",
        flow: innerFlow,
        template: {
          "api_key_literal-node": {
            name: "api_key",
            password: true,
            value: LITERAL_KEY,
            load_from_db: false,
            proxy: { id: "literal-node", field: "api_key" },
          },
        },
      },
    },
  });
  const flowWith = (...nodes: unknown[]) =>
    makeSecretFlow({
      data: { nodes, edges: [] },
    } as unknown as Partial<FlowType>);
  type GroupNode = ReturnType<typeof group>;
  const groupAt = (flow: FlowType, index = 0) =>
    flow.data!.nodes[index] as unknown as GroupNode;
  const innerFlowOf = (node: GroupNode) => node.data.node.flow as FlowType;

  it("should_clear_literal_keys_and_keep_global_variables_inside_a_group", () => {
    const flow = flowWith(group("group-1", makeSecretFlow()));

    const result = removeApiKeys(flow);

    expect(JSON.stringify(result)).not.toContain(LITERAL_KEY);
    const outer = groupAt(result);
    expect(outer.data.node.template["api_key_literal-node"].value).toBe("");
    expectSecretsScrubbed(innerFlowOf(outer));
  });

  it("should_clear_literal_keys_in_a_group_inside_a_group", () => {
    const flow = flowWith(
      group("outer", flowWith(group("inner", makeSecretFlow()))),
    );

    const result = removeApiKeys(flow);

    expect(JSON.stringify(result)).not.toContain(LITERAL_KEY);
    const inner = groupAt(innerFlowOf(groupAt(result)));
    expectSecretsScrubbed(innerFlowOf(inner));
  });

  it.each([
    ["no inner flow", undefined],
    ["a null inner flow", null],
    ["inner flow without data", { name: "x", data: null }],
    ["inner flow without nodes", { name: "x", data: { edges: [] } }],
  ])("should_not_throw_for_a_group_with_%s", (_label, innerFlow) => {
    const flow = flowWith(group("group-1", innerFlow));

    const result = removeApiKeys(flow);

    expect(
      groupAt(result).data.node.template["api_key_literal-node"].value,
    ).toBe("");
  });

  it("should_not_change_the_input_flow", () => {
    const flow = flowWith(
      group("outer", flowWith(group("inner", makeSecretFlow()))),
    );
    const before = JSON.stringify(flow);

    removeApiKeys(flow);

    expect(JSON.stringify(flow)).toBe(before);
  });
});

describe("downloadNode", () => {
  beforeEach(() => mockCustomDownloadNodeJson.mockClear());

  it("should_clear_literal_keys_and_keep_global_variables_when_a_component_is_downloaded", async () => {
    const flow = makeSecretFlow({ is_component: true });

    await downloadNode(flow);

    const [downloaded] = mockCustomDownloadNodeJson.mock.calls[0];
    expect(JSON.stringify(downloaded)).not.toContain(LITERAL_KEY);
    expectSecretsScrubbed(downloaded);
    expect(flow.data!.nodes[0].data.node!.template.api_key.value).toBe(
      LITERAL_KEY,
    );
  });
});
