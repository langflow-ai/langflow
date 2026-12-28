import { act, renderHook } from "@testing-library/react";
import type { APIClassType } from "@/types/api";

const mockMutateTemplate = jest.fn();
const mockSetNode = jest.fn();

jest.mock("../../helpers/mutate-template", () => ({
  mutateTemplate: (...args: unknown[]) => mockMutateTemplate(...args),
}));
jest.mock("@/controllers/API/queries/nodes/use-post-template-value", () => ({
  usePostTemplateValue: jest.fn(() => ({ mutateAsync: jest.fn() })),
}));
jest.mock("@/customization/utils/analytics", () => ({ track: jest.fn() }));
jest.mock("@xyflow/react", () => ({ useUpdateNodeInternals: () => jest.fn() }));
jest.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ setErrorData: jest.fn() }),
}));
jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ takeSnapshot: jest.fn() }),
}));
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ setNode: mockSetNode }),
}));

import useHandleOnNewValue from "../use-handle-new-value";

const OPENAI = [{ name: "gpt-6", provider: "OpenAI" }];
const ANTHROPIC = [{ name: "claude-opus-5", provider: "Anthropic" }];

const agentNode = (
  model: unknown,
  apiKey: Record<string, unknown>,
  modelType = "language",
): APIClassType =>
  ({
    template: {
      model: {
        type: "model",
        _input_type: "ModelInput",
        model_type: modelType,
        real_time_refresh: true,
        value: model,
      },
      api_key: {
        type: "str",
        _input_type: "SecretStrInput",
        password: true,
        ...apiKey,
      },
      token: {
        type: "str",
        _input_type: "SecretStrInput",
        value: "database-token",
        load_from_db: false,
      },
    },
  }) as unknown as APIClassType;

const RAW_KEY = { value: "typed-key", load_from_db: false };
const VARIABLE = { value: "OPENAI_API_KEY", load_from_db: true };
const EMPTY = { value: "", load_from_db: false };

/** Writes the field the way the editor does; returns the stored and the requested template. */
async function writeField(
  node: APIClassType,
  value: unknown,
  name = "model",
): Promise<{
  stored: APIClassType["template"];
  requested: APIClassType["template"];
}> {
  const { result } = renderHook(() =>
    useHandleOnNewValue({ node, nodeId: "agent-1", name }),
  );
  await act(async () => {
    await result.current.handleOnNewValue({ value: value as never });
    jest.runAllTimers();
  });
  const update = mockSetNode.mock.calls[0][1];
  return {
    stored: update({ id: "agent-1", data: { node } }).data.node.template,
    requested: mockMutateTemplate.mock.calls[0]?.[2]?.template,
  };
}

describe("useHandleOnNewValue for a model provider switch", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    mockMutateTemplate.mockClear();
    mockSetNode.mockClear();
  });
  afterEach(() => jest.useRealTimers());

  it.each([
    ["typed key", RAW_KEY],
    ["global variable", VARIABLE],
  ])(
    "drops the previous provider's %s in the same update as the model",
    async (_kind, apiKey) => {
      const { stored, requested } = await writeField(
        agentNode(OPENAI, apiKey),
        ANTHROPIC,
      );
      expect(stored.model.value).toEqual(ANTHROPIC);
      expect(stored.api_key).toMatchObject(EMPTY);
      expect(requested.api_key).toMatchObject(EMPTY);
    },
  );

  it("drops the key when the saved model does not name its provider", async () => {
    const { stored } = await writeField(
      agentNode([{ name: "gpt-6" }], RAW_KEY),
      ANTHROPIC,
    );
    expect(stored.api_key).toMatchObject(EMPTY);
  });

  it("keeps the key when another model of the same provider is picked", async () => {
    const { stored } = await writeField(agentNode(OPENAI, RAW_KEY), [
      { name: "gpt-6-mini", provider: "OpenAI" },
    ]);
    expect(stored.api_key).toMatchObject(RAW_KEY);
  });

  it("keeps the key across the two names of one provider", async () => {
    const { stored } = await writeField(
      agentNode([{ name: "granite", provider: "IBM watsonx.ai" }], RAW_KEY),
      [{ name: "granite", provider: "IBM WatsonX" }],
    );
    expect(stored.api_key).toMatchObject(RAW_KEY);
  });

  it.each([[[]], [""], [undefined]])(
    "keeps a key typed before the first model is picked (%p)",
    async (model) => {
      const { stored } = await writeField(agentNode(model, RAW_KEY), ANTHROPIC);
      expect(stored.api_key).toMatchObject(RAW_KEY);
    },
  );

  it("leaves other secrets of the component alone", async () => {
    const { stored } = await writeField(agentNode(OPENAI, RAW_KEY), ANTHROPIC);
    expect(stored.token.value).toBe("database-token");
  });

  it("leaves the key alone when a decision model changes provider", async () => {
    // The key belongs to the component's language model field.
    const { stored } = await writeField(
      agentNode(OPENAI, RAW_KEY, "decision"),
      ANTHROPIC,
    );
    expect(stored.api_key).toMatchObject(RAW_KEY);
  });

  it("keeps a key the user enters after picking the model", async () => {
    const { stored } = await writeField(
      agentNode(ANTHROPIC, EMPTY),
      "typed-key",
      "api_key",
    );
    expect(stored.api_key.value).toBe("typed-key");
  });
});
