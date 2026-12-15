/**
 * The ``action_proposal`` SSE event becomes a pending card on the assistant
 * message, and resolving it records the person's choice on that message.
 */

import { act, renderHook } from "@testing-library/react";

import type { AgenticActionProposalEvent } from "@/controllers/API/queries/agentic/types";
import { useAssistantChat } from "../use-assistant-chat";

jest.mock("@xyflow/react", () => ({
  useUpdateNodeInternals: () => () => {},
}));

type ProposalCallbacks = {
  onActionProposal: (event: AgenticActionProposalEvent) => void;
};

// Capture the callbacks the hook passes in so we can drive them in tests.
let capturedCallbacks: ProposalCallbacks | null = null;
const mockPostAssistStream = jest.fn(
  async (_req: unknown, callbacks: ProposalCallbacks) => {
    capturedCallbacks = callbacks;
  },
);
jest.mock("@/controllers/API/queries/agentic", () => ({
  postAssistStream: (req: unknown, callbacks: ProposalCallbacks) =>
    mockPostAssistStream(req, callbacks),
}));

jest.mock(
  "@/controllers/API/queries/nodes/use-post-validate-component-code",
  () => ({
    usePostValidateComponentCode: () => ({ mutateAsync: jest.fn() }),
  }),
);

jest.mock("@/hooks/use-add-component", () => ({
  useAddComponent: () => jest.fn(),
}));

jest.mock("@/hooks/flows/use-save-flow", () => ({
  __esModule: true,
  default: () => jest.fn().mockResolvedValue(undefined),
}));

jest.mock("@/stores/flowsManagerStore", () => {
  const fn = (selector: (s: { currentFlowId: string }) => unknown) =>
    selector({ currentFlowId: "test-flow-id" });
  fn.getState = () => ({ currentFlowId: "test-flow-id" });
  return { __esModule: true, default: fn };
});

jest.mock("@/stores/flowStore", () => {
  const state = {
    setNodes: jest.fn(),
    setEdges: jest.fn(),
    paste: jest.fn(),
  };
  const fn = (selector?: (s: typeof state) => unknown) =>
    selector ? selector(state) : state;
  fn.getState = () => state;
  return { __esModule: true, default: fn };
});

jest.mock("short-unique-id", () => {
  let counter = 0;
  return class ShortUniqueId {
    randomUUID() {
      counter += 1;
      return `mock-uid-${counter}`;
    }
  };
});

const TEST_MODEL = {
  id: "openai/gpt-4",
  name: "gpt-4",
  provider: "openai",
  displayName: "GPT-4",
};

function makeProposal(
  overrides: Partial<AgenticActionProposalEvent> = {},
): AgenticActionProposalEvent {
  return {
    event: "action_proposal",
    id: "proposal-1",
    kind: "create_api_key",
    payload: { name: "mcp-agent (2026-12-14)", expires_in_days: 30 },
    ...overrides,
  };
}

describe("useAssistantChat — action_proposal handler", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    capturedCallbacks = null;
  });

  it("should_add_a_pending_proposal_to_the_assistant_message", async () => {
    const { result } = renderHook(() => useAssistantChat());
    await act(async () => {
      await result.current.handleSend("create an api key", TEST_MODEL);
    });

    act(() => {
      capturedCallbacks?.onActionProposal(makeProposal());
    });

    const assistant = result.current.messages.find(
      (m) => m.role === "assistant",
    );
    expect(assistant?.actionProposals).toEqual([
      {
        id: "proposal-1",
        kind: "create_api_key",
        payload: { name: "mcp-agent (2026-12-14)", expires_in_days: 30 },
        status: "pending",
      },
    ]);
  });

  it("should_record_the_persons_choice_on_the_proposal", async () => {
    const { result } = renderHook(() => useAssistantChat());
    await act(async () => {
      await result.current.handleSend("restore the old version", TEST_MODEL);
    });
    act(() => {
      capturedCallbacks?.onActionProposal(
        makeProposal({ id: "p-a", kind: "restore_flow_version" }),
      );
      capturedCallbacks?.onActionProposal(makeProposal({ id: "p-b" }));
    });
    const assistant = result.current.messages.find(
      (m) => m.role === "assistant",
    );

    act(() => {
      result.current.handleResolveAction(assistant!.id, "p-a", "dismissed");
    });

    const updated = result.current.messages.find((m) => m.role === "assistant");
    expect(updated?.actionProposals?.map((p) => [p.id, p.status])).toEqual([
      ["p-a", "dismissed"],
      ["p-b", "pending"],
    ]);
  });

  it("should_ignore_a_proposal_with_an_unknown_kind_or_no_payload", async () => {
    const { result } = renderHook(() => useAssistantChat());
    await act(async () => {
      await result.current.handleSend("create an api key", TEST_MODEL);
    });

    act(() => {
      capturedCallbacks?.onActionProposal({
        ...makeProposal({ id: "p-x" }),
        kind: "delete_everything" as AgenticActionProposalEvent["kind"],
      });
      capturedCallbacks?.onActionProposal({
        ...makeProposal({ id: "p-y" }),
        payload: null as unknown as Record<string, unknown>,
      });
    });

    const assistant = result.current.messages.find(
      (m) => m.role === "assistant",
    );
    expect(assistant?.actionProposals ?? []).toEqual([]);
  });
});
