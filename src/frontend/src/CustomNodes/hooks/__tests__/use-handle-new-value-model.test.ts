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

const GPT = [{ name: "gpt-4o", provider: "OpenAI", metadata: {} }];
const GEMINI = [
  { name: "gemini-2.5-flash", provider: "Google Generative AI", metadata: {} },
];

const agentNode = (): APIClassType =>
  ({
    template: {
      model: {
        type: "model",
        _input_type: "ModelInput",
        real_time_refresh: true,
        value: GPT,
      },
      api_key: { _input_type: "SecretStrInput", value: "sk-openai" },
      system_prompt: {
        type: "str",
        _input_type: "MultilineInput",
        real_time_refresh: true,
        value: "be brief",
      },
    },
  }) as unknown as APIClassType;

const changeField = async (name: string, value: unknown) => {
  const { result } = renderHook(() =>
    useHandleOnNewValue({ node: agentNode(), nodeId: "agent-1", name }),
  );
  await act(async () => {
    await result.current.handleOnNewValue({ value });
    jest.runAllTimers();
  });
};

describe("useHandleOnNewValue for a model switch (LE-3740)", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    mockMutateTemplate.mockClear();
    mockSetNode.mockClear();
  });
  afterEach(() => jest.useRealTimers());

  it("tells the backend which model the node had before the switch", async () => {
    await changeField("model", GEMINI);

    const requestNode = mockMutateTemplate.mock.calls[0][2] as APIClassType;
    expect(requestNode.template.model.value).toEqual(GEMINI);
    expect(requestNode.template._frontend_node_previous_model).toEqual({
      value: GPT,
    });
  });

  it("keeps the request-only previous model out of the stored node", async () => {
    await changeField("model", GEMINI);

    const update = mockSetNode.mock.calls[0][1];
    const stored =
      typeof update === "function"
        ? update({ id: "agent-1", data: { node: agentNode() } })
        : update;
    expect(
      stored.data.node.template._frontend_node_previous_model,
    ).toBeUndefined();
  });

  it("sends no previous model when another field changes", async () => {
    await changeField("system_prompt", "be verbose");

    const requestNode = mockMutateTemplate.mock.calls[0][2] as APIClassType;
    expect(requestNode.template._frontend_node_previous_model).toBeUndefined();
  });
});
