import { act, renderHook } from "@testing-library/react";
import useFlowStore from "@/stores/flowStore";

import type { AssistantMessage } from "../../assistant-panel.types";
import { useAssistantChat } from "../use-assistant-chat";
import { useSessionHistory } from "../use-session-history";

jest.mock("@xyflow/react", () => ({
  useUpdateNodeInternals: () => () => {},
}));

const mockPostAssistStream = jest.fn();
jest.mock("@/controllers/API/queries/agentic", () => ({
  postAssistStream: (...args: unknown[]) => mockPostAssistStream(...args),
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
  default: () => jest.fn(),
}));

let mockProjectId = "project-1";
let mockFlowId = "flow-1";
jest.mock("@/stores/flowsManagerStore", () => {
  const getState = () => ({
    currentFlowId: mockFlowId,
    currentFlow: { folder_id: mockProjectId },
  });
  const fn = (selector: (state: ReturnType<typeof getState>) => unknown) =>
    selector(getState());
  fn.getState = getState;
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

type Callbacks = Record<string, Function>;

const SETTINGS_CARD = {
  event: "flow_update",
  action: "edit_project_config",
  id: "cfg-1",
  project_id: "project-1",
  project_name: "Support harness",
  changes: [
    {
      key: "n_messages",
      label: "History messages",
      before: null,
      after: 7,
      removed: false,
      before_text: null,
      after_text: "7",
    },
  ],
};

function complete(callbacks: Callbacks, restoreVersionId: string) {
  callbacks.onComplete({
    event: "complete",
    data: { result: "Done.", restore_version_id: restoreVersionId },
  });
}

function mockTurn(restoreVersionId: string, withSettingsCard = false) {
  mockPostAssistStream.mockImplementationOnce(
    async (_req: unknown, callbacks: Callbacks) => {
      if (withSettingsCard) callbacks.onFlowUpdate(SETTINGS_CARD);
      complete(callbacks, restoreVersionId);
    },
  );
}

function renderChat() {
  return renderHook(() => {
    const chat = useAssistantChat();
    const history = useSessionHistory(
      chat.sessionId,
      chat.messages,
      chat.loadSession,
    );
    return { chat, history };
  });
}

type Chat = ReturnType<typeof renderChat>["result"];

async function send(result: Chat, content: string) {
  await act(async () => {
    await result.current.chat.handleSend(content, TEST_MODEL);
  });
}

async function resolveSettingsCard(
  result: Chat,
  status: "applied" | "dismissed",
  summary?: { fields_skipped: number; flows_locked: number },
  rewrittenFlowIds?: string[],
) {
  const withCard = result.current.chat.messages.find((m) =>
    m.flowActions?.some((a) => a.id === SETTINGS_CARD.id),
  )!;
  await act(async () => {
    await result.current.chat.handleUpdateFlowAction(
      withCard.id,
      SETTINGS_CARD.id,
      status,
      summary,
      rewrittenFlowIds,
    );
  });
}

function restorePoints(messages: AssistantMessage[]) {
  return messages.flatMap((m) =>
    m.restoreVersionId ? [m.restoreVersionId] : [],
  );
}

describe("useAssistantChat — restore points after a harness settings card", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    localStorage.clear();
    mockProjectId = "project-1";
    mockFlowId = "flow-1";
    mockPostAssistStream.mockReset().mockResolvedValue(undefined);
  });

  it("drops the restore point of the turn whose settings card was applied", async () => {
    mockTurn("ver-1", true);
    const { result } = renderChat();
    await send(result, "keep 7 history messages");

    await resolveSettingsCard(result, "applied");

    expect(restorePoints(result.current.chat.messages)).toEqual([]);
  });

  it("drops a later turn's restore point when an earlier turn's settings card is applied", async () => {
    mockTurn("ver-1", true);
    mockTurn("ver-2");
    const { result } = renderChat();
    await send(result, "keep 7 history messages");
    await send(result, "add a prompt component");
    expect(restorePoints(result.current.chat.messages)).toEqual([
      "ver-1",
      "ver-2",
    ]);

    await resolveSettingsCard(result, "applied");

    expect(restorePoints(result.current.chat.messages)).toEqual([]);
  });

  it("drops the restore point of a turn still running when a settings card is applied", async () => {
    mockTurn("ver-1", true);
    let finishTurn: () => void = () => {};
    mockPostAssistStream.mockImplementationOnce(
      (_req: unknown, callbacks: Callbacks) =>
        new Promise<void>((resolve) => {
          finishTurn = () => {
            complete(callbacks, "ver-2");
            resolve();
          };
        }),
    );
    const { result } = renderChat();
    await send(result, "keep 7 history messages");
    let running: Promise<void>;
    act(() => {
      running = result.current.chat.handleSend(
        "add a prompt component",
        TEST_MODEL,
      );
    });

    await resolveSettingsCard(result, "applied");
    await act(async () => {
      finishTurn();
      await running;
    });

    expect(restorePoints(result.current.chat.messages)).toEqual([]);
  });

  it("keeps the restore point when the settings card is dismissed", async () => {
    mockTurn("ver-1", true);
    const { result } = renderChat();
    await send(result, "keep 7 history messages");

    await resolveSettingsCard(result, "dismissed");

    expect(restorePoints(result.current.chat.messages)).toEqual(["ver-1"]);
  });

  it.each([
    ["applied", 0],
    ["dismissed", 1],
  ] as const)(
    "reverts an older canvas proposal only if settings were not applied (%s)",
    async (status, calls) => {
      mockTurn("ver-1");
      mockTurn("ver-2", true);
      const { result } = renderChat();
      await send(result, "add a prompt component");
      await send(result, "keep 7 history messages");
      const { messages, sessionId, loadSession } = result.current.chat;
      const older = messages.find(
        (message) => message.restoreVersionId === "ver-1",
      )!;
      const snapshot = { nodes: [], edges: [] };
      act(() =>
        loadSession(
          sessionId,
          messages.map((message) =>
            message === older
              ? { ...message, flowProposalSnapshot: snapshot }
              : message,
          ),
        ),
      );
      const restore = jest
        .spyOn(useFlowStore.getState(), "setNodesAndEdges")
        .mockImplementation(() => {});
      try {
        await resolveSettingsCard(result, status);
        act(() => result.current.chat.handleRevertFlowProposal(older.id));
        expect(restore).toHaveBeenCalledTimes(calls);
      } finally {
        restore.mockRestore();
      }
    },
  );

  it("keeps the restore point when a field edit card is applied", async () => {
    mockPostAssistStream.mockImplementationOnce(
      async (_req: unknown, callbacks: Callbacks) => {
        callbacks.onFlowUpdate({
          event: "flow_update",
          action: "edit_field",
          id: "edit-1",
          description: "Set temperature",
          component_id: "c1",
          component_type: "OpenAIModel",
          field: "temperature",
          old_value: 0.1,
          new_value: 0.5,
          patch: [],
        });
        complete(callbacks, "ver-1");
      },
    );
    const { result } = renderChat();
    await send(result, "set temperature to 0.5");
    const withEdit = result.current.chat.messages.find(
      (m) => m.flowActions?.length,
    )!;

    await act(async () => {
      await result.current.chat.handleUpdateFlowAction(
        withEdit.id,
        "edit-1",
        "applied",
      );
    });

    expect(restorePoints(result.current.chat.messages)).toEqual(["ver-1"]);
  });

  it("keeps the restore point of a turn sent after the settings card was applied", async () => {
    mockTurn("ver-1", true);
    mockTurn("ver-2");
    const { result } = renderChat();
    await send(result, "keep 7 history messages");
    await resolveSettingsCard(result, "applied");

    await send(result, "add a prompt component");

    expect(restorePoints(result.current.chat.messages)).toEqual(["ver-2"]);
  });

  it("keeps the save counts but not the old restore points after a reload", async () => {
    mockTurn("ver-1", true);
    mockTurn("ver-2");
    const first = renderChat();
    await send(first.result, "keep 7 history messages");
    await send(first.result, "add a prompt component");
    const summary = { fields_skipped: 2, flows_locked: 1 };
    await resolveSettingsCard(first.result, "applied", summary);
    const { sessionId } = first.result.current.chat;
    first.unmount();

    const { result } = renderChat();
    act(() => result.current.history.switchSession(sessionId));

    const messages = result.current.chat.messages;
    expect(messages.flatMap((m) => m.flowActions ?? [])).toEqual([
      expect.objectContaining({ status: "applied", summary }),
    ]);
    expect(restorePoints(messages)).toEqual([]);
  });

  it("retires older conversations' restore points without retiring later turns", async () => {
    mockTurn("old");
    mockTurn("settings", true);
    mockTurn("new");
    const first = renderChat();
    await send(first.result, "add a prompt");
    const earlier = first.result.current.chat.sessionId;
    act(() => first.result.current.chat.handleClearHistory());
    await send(first.result, "keep 7 history messages");
    await resolveSettingsCard(first.result, "applied");
    const applied = first.result.current.chat.sessionId;
    act(() => first.result.current.history.switchSession(earlier));
    expect(restorePoints(first.result.current.chat.messages)).toEqual([]);
    await send(first.result, "add a model");
    act(() => first.result.current.history.switchSession(applied));
    first.unmount();

    const { result } = renderChat();
    act(() => result.current.history.switchSession(earlier));
    expect(restorePoints(result.current.chat.messages)).toEqual(["new"]);
  });

  it("retires restore points even if the user changes chat before Apply finishes", async () => {
    mockTurn("old");
    mockTurn("settings", true);
    const { result } = renderChat();
    await send(result, "add a prompt");
    const earlier = result.current.chat.sessionId;
    act(() => result.current.chat.handleClearHistory());
    await send(result, "keep 7 history messages");
    const { messages, handleUpdateFlowAction, sessionId } = result.current.chat;
    const card = messages.find((message) => message.flowActions?.length)!;
    act(() => result.current.history.switchSession(earlier));
    await act(() =>
      handleUpdateFlowAction(card.id, SETTINGS_CARD.id, "applied"),
    );
    expect(restorePoints(result.current.chat.messages)).toEqual([]);
    act(() => result.current.history.switchSession(sessionId));
    expect(restorePoints(result.current.chat.messages)).toEqual([]);
  });

  it("retires saved conversations only in the affected project across reloads", async () => {
    mockTurn("other");
    mockTurn("old");
    mockTurn("settings", true);
    mockProjectId = "project-2";
    mockFlowId = "flow-2";
    const other = renderChat();
    await send(other.result, "add a model");
    const unrelated = other.result.current.chat.sessionId;
    other.unmount();

    mockProjectId = "project-1";
    mockFlowId = "flow-1";
    const first = renderChat();
    await send(first.result, "add a prompt");
    const earlier = first.result.current.chat.sessionId;
    act(() => first.result.current.chat.handleClearHistory());
    await send(first.result, "keep 7 history messages");
    await resolveSettingsCard(first.result, "applied");
    first.unmount();

    const reopened = renderChat();
    act(() => reopened.result.current.history.switchSession(earlier));
    expect(restorePoints(reopened.result.current.chat.messages)).toEqual([]);
    reopened.unmount();

    mockProjectId = "project-2";
    mockFlowId = "flow-2";
    const { result } = renderChat();
    act(() => result.current.history.switchSession(unrelated));
    expect(restorePoints(result.current.chat.messages)).toEqual(["other"]);
  });

  it.each(["flow-1", "flow-2"])(
    "retires an earlier project's restore point for a moved flow when Apply runs on %s",
    async (openFlowId) => {
      mockTurn("before-move");
      mockTurn("settings", true);
      mockTurn("after-apply");
      mockProjectId = "project-2";
      const original = renderChat();
      await send(original.result, "add a prompt");
      const earlier = original.result.current.chat.sessionId;
      original.unmount();

      mockProjectId = "project-1";
      mockFlowId = openFlowId;
      const settings = renderChat();
      await send(settings.result, "keep 7 history messages");
      await resolveSettingsCard(settings.result, "applied", undefined, [
        "flow-1",
      ]);
      settings.unmount();

      mockFlowId = "flow-1";
      const { result } = renderChat();
      act(() => result.current.history.switchSession(earlier));
      expect(restorePoints(result.current.chat.messages)).toEqual([]);
      await send(result, "add a model");
      expect(restorePoints(result.current.chat.messages)).toEqual([
        "after-apply",
      ]);
    },
  );
});
