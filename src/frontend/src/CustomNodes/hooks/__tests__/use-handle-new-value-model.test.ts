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
const GEMINI_PRO = [
  { name: "gemini-2.5-pro", provider: "Google Generative AI", metadata: {} },
];

const OPENAI_KEY = "sk-openai"; // pragma: allowlist secret

const agentNode = (model: unknown = GPT, apiKey = OPENAI_KEY): APIClassType =>
  ({
    template: {
      model: {
        type: "model",
        _input_type: "ModelInput",
        real_time_refresh: true,
        value: model,
      },
      api_key: { _input_type: "SecretStrInput", value: apiKey },
      system_prompt: {
        type: "str",
        _input_type: "MultilineInput",
        real_time_refresh: true,
        value: "be brief",
      },
    },
  }) as unknown as APIClassType;

// Each edit re-renders the hook with the node the store now holds, as the canvas does.
const editModelTwice = async (
  first: unknown,
  second: unknown,
  { answerFirst = false } = {},
) => {
  const { result, rerender } = renderHook(
    ({ node }) =>
      useHandleOnNewValue({ node, nodeId: "agent-1", name: "model" }),
    { initialProps: { node: agentNode() } },
  );
  await act(async () => {
    await result.current.handleOnNewValue({ value: first });
    jest.runAllTimers();
  });
  const answered = agentNode(first, answerFirst ? "" : OPENAI_KEY);
  if (answerFirst) {
    const setNodeClass = mockMutateTemplate.mock.calls[0][3];
    act(() => setNodeClass(answered));
  }
  rerender({ node: answered });
  await act(async () => {
    await result.current.handleOnNewValue({ value: second });
    jest.runAllTimers();
  });
  const secondRequest = mockMutateTemplate.mock.calls[1][2] as APIClassType;
  return secondRequest.template._frontend_node_previous_model;
};

// The first model request fails, so its switch never clears the OpenAI key.
const editAfterFailedSwitch = async (field: string, value: unknown) => {
  const model = renderHook(
    ({ node }) =>
      useHandleOnNewValue({ node, nodeId: "agent-1", name: "model" }),
    { initialProps: { node: agentNode() } },
  );
  await act(async () => {
    await model.result.current.handleOnNewValue({ value: GEMINI });
    jest.runAllTimers();
  });
  const other = renderHook(() =>
    useHandleOnNewValue({
      node: agentNode(GEMINI),
      nodeId: "agent-1",
      name: field,
    }),
  );
  await act(async () => {
    await other.result.current.handleOnNewValue({ value });
    jest.runAllTimers();
  });
  model.rerender({ node: agentNode(GEMINI) });
  await act(async () => {
    await model.result.current.handleOnNewValue({ value: GEMINI_PRO });
    jest.runAllTimers();
  });
  const modelRequests = mockMutateTemplate.mock.calls.filter(
    (call) => (call[2] as APIClassType).template._frontend_node_previous_model,
  );
  return (modelRequests.at(-1)![2] as APIClassType).template
    ._frontend_node_previous_model;
};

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

  it("keeps the model that owns the key while an earlier switch is unanswered", async () => {
    const previous = await editModelTwice(GEMINI, GEMINI_PRO);

    expect(previous).toEqual({ value: GPT });
  });

  it("sends the original model when edits return to it before an answer", async () => {
    const previous = await editModelTwice(GEMINI, GPT);

    expect(previous).toEqual({ value: GPT });
  });

  it("sends the answered model once the backend has applied a switch", async () => {
    const previous = await editModelTwice(GEMINI, GPT, { answerFirst: true });

    expect(previous).toEqual({ value: GEMINI });
  });

  it("sends the current model once the user enters a key for it", async () => {
    const previous = await editAfterFailedSwitch("api_key", "google-key");

    expect(previous).toEqual({ value: GEMINI });
  });

  it("keeps the key owner when a field that is not a credential changes", async () => {
    const previous = await editAfterFailedSwitch("system_prompt", "be verbose");

    expect(previous).toEqual({ value: GPT });
  });
});
