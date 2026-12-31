import type { FlowType } from "@/types/flow";

export const LITERAL_KEY = "sk-literal-typed-into-node";
export const GLOBAL_VARIABLE = "OPENAI_API_KEY";

const genericNode = (id: string, apiKey: Record<string, unknown>) => ({
  id,
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: {
    id,
    type: "OpenAIModel",
    node: {
      display_name: "OpenAI",
      template: {
        api_key: { name: "api_key", password: true, ...apiKey },
        model_name: { name: "model_name", value: "gpt-4o-mini" },
      },
    },
  },
});

// One node with a literal key typed in, one with a global variable selected.
export function makeSecretFlow(overrides: Partial<FlowType> = {}): FlowType {
  return {
    id: "flow-secret",
    name: "Secret flow",
    description: "has keys",
    is_component: false,
    data: {
      nodes: [
        genericNode("literal-node", {
          value: LITERAL_KEY,
          load_from_db: false,
        }),
        genericNode("global-node", {
          value: GLOBAL_VARIABLE,
          load_from_db: true,
        }),
      ],
      edges: [],
      viewport: { x: 0, y: 0, zoom: 1 },
    },
    ...overrides,
  } as unknown as FlowType;
}

type ExportedNode = {
  id: string;
  data: { node: { template: Record<string, { value?: unknown }> } };
};

export function expectSecretsScrubbed(exported: {
  data?: { nodes: ExportedNode[] } | null;
}) {
  const byId = Object.fromEntries(
    (exported.data?.nodes ?? []).map((node) => [
      node.id,
      node.data.node.template,
    ]),
  );
  expect(byId["literal-node"].api_key.value).toBe("");
  expect(byId["global-node"].api_key.value).toBe(GLOBAL_VARIABLE);
  expect(byId["literal-node"].model_name.value).toBe("gpt-4o-mini");
}
