import { act, renderHook } from "@testing-library/react";

import type { AssistantMessage } from "../../assistant-panel.types";
import { useAssistantChat } from "../use-assistant-chat";
import { useSessionHistory } from "../use-session-history";

/**
 * Restore points and harness settings cards.
 *
 * Each flow-request turn carries the flow version the backend saved before it
 * ran, and the panel offers "Revert this edit" on the latest one. Applying a
 * harness settings card saves the project, which rewrites the flow. Restoring a
 * version saved before that would put the flow back while the project kept the
 * new settings, so no message may keep such a restore point.
 */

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

jest.mock("@/stores/flowsManagerStore", () => {
  const fn = (selector: (state: { currentFlowId: string }) => unknown) =>
    selector({ currentFlowId: "test-flow-id" });
  fn.getState = () => ({ currentFlowId: "test-flow-id" });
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

/** One flow-request turn whose restore point the backend saved before it ran. */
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
) {
  const withCard = result.current.chat.messages.find((m) =>
    m.flowActions?.some((a) => a.id === SETTINGS_CARD.id),
  )!;
  await act(async () => {
    await result.current.chat.handleUpdateFlowAction(
      withCard.id,
      SETTINGS_CARD.id,
      status,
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
    mockPostAssistStream.mockResolvedValue(undefined);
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

  it("keeps the dropped restore points dropped after a reload", async () => {
    mockTurn("ver-1", true);
    mockTurn("ver-2");
    const first = renderChat();
    await send(first.result, "keep 7 history messages");
    await send(first.result, "add a prompt component");
    await resolveSettingsCard(first.result, "applied");
    const { sessionId } = first.result.current.chat;
    first.unmount();

    const { result } = renderChat();
    act(() => result.current.history.switchSession(sessionId));

    const messages = result.current.chat.messages;
    expect(
      messages.flatMap((m) => m.flowActions ?? []).map((a) => a.status),
    ).toEqual(["applied"]);
    expect(restorePoints(messages)).toEqual([]);
  });
});
