import {
  act,
  render,
  renderHook,
  screen,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api } from "@/controllers/API/api";
import { useUnsavedChanges } from "@/hooks/use-unsaved-changes";
import useAlertStore from "@/stores/alertStore";
import useAuthStore from "@/stores/authStore";
import type { FlowConflict } from "@/stores/flowConflictStore";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { AllNodeType, FlowType } from "@/types/flow";
import { saveConflictDraft } from "@/utils/conflict-draft";
import { clearLoadRefreshes, recordLoadRewrite } from "@/utils/load-refreshes";
import { ConflictBanner } from "../ConflictBanner";
import DuplicateFlowModal from "../DuplicateFlowModal";
import RestoreDraftBanner from "../RestoreDraftBanner";

const mockForkFlow = jest.fn();
const mockOverwriteFlow = jest.fn();

jest.mock("react-router-dom", () => ({
  ...jest.requireActual("react-router-dom"),
  useNavigate: () => jest.fn(),
}));

jest.mock(
  "@/controllers/API/queries/flow-version/use-post-create-snapshot",
  () => ({
    usePostCreateSnapshot: () => ({
      mutateAsync: jest.fn().mockResolvedValue({}),
      isPending: false,
    }),
  }),
);

jest.mock("@/controllers/API/queries/flows/use-post-fork-flow", () => ({
  usePostForkFlow: () => ({ mutate: mockForkFlow, isPending: false }),
}));

jest.mock("@/controllers/API/queries/flows/use-post-overwrite-flow", () => ({
  usePostOverwriteFlow: () => ({ mutate: mockOverwriteFlow, isPending: false }),
}));

const node = (
  id: string,
  displayName: string,
  value: string,
  password = false,
): AllNodeType =>
  ({
    id,
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id,
      type: "Component",
      node: {
        display_name: displayName,
        description: "",
        documentation: "",
        template: {
          text: {
            type: "str",
            required: false,
            list: false,
            show: true,
            readonly: false,
            display_name: "Text",
            value,
            password,
          },
        },
      },
    },
  }) as unknown as AllNodeType;

const conflict = (): FlowConflict => ({
  flowId: "flow-1",
  author: { id: "user-2", username: "carlos" },
  isSelf: false,
  modifiedAt: "2026-09-02T10:00:00Z",
  expectedToken: "token-a",
  currentToken: "token-b",
  theirFlow: {
    id: "flow-1",
    version_token: "token-b",
    name: "probe",
    description: "",
    data: {
      nodes: [
        node("prompt-1", "Prompt Template", "base"),
        node("chat-1", "Chat Input", "theirs"),
      ],
      edges: [],
      viewport: { x: 0, y: 0, zoom: 1 },
    },
  },
});

/** A conflict registered while the dialog is still closed, as a refused save leaves it. */
const seedRefusedSave = () => {
  useFlowsManagerStore.setState({
    currentFlow: {
      id: "flow-1",
      name: "probe",
      description: "",
      data: {
        nodes: [
          node("prompt-1", "Prompt Template", "base"),
          node("chat-1", "Chat Input", "base"),
        ],
        edges: [],
        viewport: { x: 0, y: 0, zoom: 1 },
      },
    },
  });
  useFlowStore.setState({
    nodes: [
      node("prompt-1", "Prompt Template", "base"),
      node("chat-1", "Chat Input", "base"),
    ],
    edges: [],
  });
  useFlowConflictStore.setState({
    conflict: conflict(),
    dialogOpen: false,
    abandonedFlowIds: new Set<string>(),
  });
};

/** What the person types after the refusal, while the banner stands. */
const editAfterRefusal = () =>
  act(() => {
    useFlowStore.setState({
      nodes: [
        node("prompt-1", "Prompt Template", "typed after the refusal"),
        node("chat-1", "Chat Input", "base"),
      ],
    });
  });

/** The 422 a write gets when an MCP server config the flow carries fails validation. */
const validationRejection = {
  response: {
    status: 422,
    data: {
      detail: [
        {
          type: "value_error",
          loc: [],
          msg: "Value error, Environment variable 'NODE_OPTIONS' is not allowed for security reasons",
        },
      ],
    },
  },
};

const textOf = (data: { nodes: AllNodeType[] }, id: string) =>
  (
    data.nodes.find((candidate) => candidate.id === id)?.data
      .node as unknown as {
      template: { text: { value: string } };
    }
  ).template.text.value;

describe("DuplicateFlowModal after a refused save", () => {
  beforeEach(() => {
    mockForkFlow.mockReset();
    mockOverwriteFlow.mockReset();
    seedRefusedSave();
  });

  it("blocks overwriting an unread version until a retry loads its graph and token", async () => {
    const user = userEvent.setup();
    useFlowConflictStore.setState({
      conflict: { ...conflict(), theirFlow: null },
      dialogOpen: true,
    });
    const get = jest
      .spyOn(api, "get")
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({
        data: { ...conflict().theirFlow!, version_token: "token-c" },
      });
    try {
      render(<DuplicateFlowModal />);
      const overwrite = screen.getByTestId("confirm-overwrite-flow");
      expect(overwrite).toBeDisabled();
      expect(
        screen.queryByText(/No changes to choose/),
      ).not.toBeInTheDocument();
      expect(screen.getByTestId("confirm-duplicate-flow")).toBeEnabled();
      expect(screen.getByTestId("dialog-load-latest-button")).toBeEnabled();
      const retry = screen.getByRole("button", { name: "Retry" });
      await user.click(retry);
      await user.click(overwrite);
      expect(mockOverwriteFlow).not.toHaveBeenCalled();
      await user.click(retry);
      expect(
        await screen.findByTestId("conflict-change-theirs-node:chat-1"),
      ).toBeVisible();
      await user.click(overwrite);
      expect(mockOverwriteFlow.mock.calls[0][0].reviewedVersionToken).toBe(
        "token-c",
      );
    } finally {
      get.mockRestore();
    }
  });

  it("asks again when the server replaces the graph under review", async () => {
    const user = userEvent.setup();
    const version = (token: string) => ({
      ...conflict().theirFlow!,
      version_token: token,
      data: {
        ...conflict().theirFlow!.data!,
        nodes: [
          node("prompt-1", "Prompt Template", token),
          node("chat-1", "Chat Input", token),
        ],
      },
    });
    useFlowStore.setState({
      nodes: [
        node("prompt-1", "Prompt Template", "base"),
        node("chat-1", "Chat Input", "mine"),
      ],
    });
    const store = useFlowConflictStore.getState();
    store.setTheirFlow(version("token-b"));
    store.openDialog();
    render(<DuplicateFlowModal />);
    const additional = () =>
      within(
        screen.getByTestId("conflict-change-theirs-node:prompt-1"),
      ).getByRole("checkbox");
    await user.click(additional());
    expect(additional()).toBeChecked();
    await user.click(screen.getByTestId("conflict-toggle-node:chat-1"));
    await user.click(screen.getByRole("radio", { name: /keep my version/i }));
    expect(screen.getByTestId("confirm-overwrite-flow")).toBeEnabled();

    act(store.closeDialog);
    act(() => store.setTheirFlow(version("token-c")));
    act(store.openDialog);
    expect(screen.getByTestId("confirm-overwrite-flow")).toBeDisabled();
    expect(additional()).not.toBeChecked();
  });

  it("should_list_an_edit_made_after_the_refusal_when_the_dialog_opens", async () => {
    render(<DuplicateFlowModal />);
    editAfterRefusal();

    act(() => useFlowConflictStore.getState().openDialog());

    expect(
      await screen.findByTestId("conflict-change-mine-node:prompt-1"),
    ).toBeInTheDocument();
  });

  it("should_carry_an_edit_made_after_the_refusal_into_the_duplicate", async () => {
    const user = userEvent.setup();
    render(<DuplicateFlowModal />);
    editAfterRefusal();

    act(() => useFlowConflictStore.getState().openDialog());
    await user.click(await screen.findByTestId("confirm-duplicate-flow"));

    expect(mockForkFlow).toHaveBeenCalledTimes(1);
    const [{ data }] = mockForkFlow.mock.calls[0];
    expect(textOf(data, "prompt-1")).toBe("typed after the refusal");
  });

  it("should_not_list_a_load_time_refresh_as_my_change", async () => {
    recordLoadRewrite(
      "flow-1",
      "prompt-1",
      { text: { value: "base" } } as never,
      { text: { value: "refreshed on open" } } as never,
    );
    act(() => {
      useFlowStore.setState({
        nodes: [
          node("prompt-1", "Prompt Template", "refreshed on open"),
          node("chat-1", "Chat Input", "base"),
        ],
      });
    });

    render(<DuplicateFlowModal />);
    act(() => useFlowConflictStore.getState().openDialog());

    expect(await screen.findByTestId("duplicate-flow-modal")).toBeVisible();
    expect(
      screen.queryByTestId("conflict-change-mine-node:prompt-1"),
    ).not.toBeInTheDocument();
    clearLoadRefreshes();
  });

  it("should_carry_an_edit_made_after_the_refusal_into_the_update", async () => {
    const user = userEvent.setup();
    render(<DuplicateFlowModal />);
    editAfterRefusal();

    act(() => useFlowConflictStore.getState().openDialog());
    await user.click(await screen.findByTestId("confirm-overwrite-flow"));

    expect(mockOverwriteFlow).toHaveBeenCalledTimes(1);
    const [{ data }] = mockOverwriteFlow.mock.calls[0];
    expect(textOf(data, "prompt-1")).toBe("typed after the refusal");
    expect(textOf(data, "chat-1")).toBe("base");
  });

  it("should_keep_the_version_it_wrote_when_the_flows_list_is_set_again", async () => {
    const user = userEvent.setup();
    useFlowsManagerStore.setState({
      currentFlowId: "flow-1",
      flows: [
        {
          ...useFlowsManagerStore.getState().currentFlow!,
          version_token: "token-a",
        },
      ],
    });
    useFlowsManagerStore.getState().takeSnapshot();
    editAfterRefusal();
    render(<DuplicateFlowModal />);
    act(() => useFlowConflictStore.getState().openDialog());
    await user.click(await screen.findByTestId("confirm-overwrite-flow"));
    const [request, { onSuccess }] = mockOverwriteFlow.mock.calls[0];

    act(() =>
      onSuccess({
        ...conflict().theirFlow,
        data: request.data,
        version_token: "token-c",
        updated_at: "2026-09-02T10:05:00Z",
      }),
    );
    const { flows, setFlows } = useFlowsManagerStore.getState();
    act(() => setFlows([...flows!, { id: "flow-2", name: "other" } as never]));
    act(() => useFlowsManagerStore.getState().undo());

    expect(textOf(useFlowStore.getState(), "prompt-1")).toBe(
      "typed after the refusal",
    );
    expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
      "token-c",
    );
    expect(renderHook(() => useUnsavedChanges()).result.current).toBe(false);
  });

  it.each([
    { behavior: "preserve a marked key", legacy: false },
    { behavior: "keep a cleared legacy key empty", legacy: true },
  ])(
    "should $behavior when updating from a restored draft",
    async ({ legacy }) => {
      const user = userEvent.setup();
      const userId = "user-restore";
      const savedKey = "fixture-saved-key";
      const otherKey = "fixture-other-key";
      const flow = (
        text: string,
        version: string,
        key = savedKey,
        secondKey = otherKey,
      ): FlowType => ({
        id: "flow-1",
        name: "probe",
        description: "",
        version_token: version,
        data: {
          nodes: [
            node("chat-1", "Chat Input", text),
            node("model-1", "Model", key, true),
            node("model-2", "Other Model", secondKey, true),
          ],
          edges: [],
          viewport: { x: 0, y: 0, zoom: 1 },
        },
      });
      const saved = flow("theirs", "token-b");
      const storageKey = `lf_draft_${userId}_flow-1`;
      if (legacy) {
        // The older scrubber emptied the second model's key and set the draft-wide flag.
        localStorage.setItem(
          storageKey,
          JSON.stringify({
            flowId: saved.id,
            userId,
            data: flow("mine", "token-a", "", "").data,
            baseData: flow("base", "token-a", "", "").data,
            savedAt: "2026-09-02T10:00:00Z",
            versionToken: "token-a",
            secretsCleared: true,
          }),
        );
      } else {
        saveConflictDraft(
          userId,
          flow("mine", "token-a"),
          "token-a",
          flow("base", "token-a").data,
        );
      }
      useAuthStore.setState({
        userData: {
          id: userId,
          username: "qa",
          is_active: true,
          is_superuser: false,
          profile_image: null,
          create_at: new Date(),
          updated_at: new Date(),
        },
      });
      useFlowsManagerStore.setState({
        currentFlow: saved,
        currentFlowId: saved.id,
      });
      useFlowStore.setState({ currentFlow: saved, nodes: saved.data?.nodes });
      useFlowConflictStore.getState().clearConflict();
      const get = jest
        .spyOn(api, "get")
        .mockResolvedValueOnce({ data: { version_token: saved.version_token } })
        .mockResolvedValueOnce({ data: saved });

      try {
        render(
          <>
            <RestoreDraftBanner flowId={saved.id} />
            <ConflictBanner flowId={saved.id} />
            <DuplicateFlowModal />
          </>,
        );
        await user.click(await screen.findByTestId("restore-draft-button"));
        await user.click(
          await screen.findByTestId("flow-conflict-review-button"),
        );
        await user.click(
          await screen.findByTestId("conflict-toggle-node:chat-1"),
        );
        if (!legacy) {
          expect(
            screen.queryByTestId("conflict-change-theirs-node:model-1"),
          ).not.toBeInTheDocument();
        }
        await user.click(
          screen.getByRole("radio", { name: /keep my version/i }),
        );
        await user.click(screen.getByTestId("confirm-overwrite-flow"));

        expect(mockOverwriteFlow).toHaveBeenCalledTimes(1);
        const [{ data }] = mockOverwriteFlow.mock.calls[0];
        expect(textOf(data, "chat-1")).toBe("mine");
        expect(textOf(data, "model-1")).toBe(legacy ? "" : savedKey);
        expect(localStorage.getItem(storageKey)).not.toContain(savedKey);
      } finally {
        get.mockRestore();
        act(() => useAuthStore.setState({ userData: null }));
        localStorage.removeItem(storageKey);
      }
    },
  );

  it("should_list_why_the_duplicate_was_rejected", async () => {
    const user = userEvent.setup();
    render(<DuplicateFlowModal />);

    act(() => useFlowConflictStore.getState().openDialog());
    await user.click(await screen.findByTestId("confirm-duplicate-flow"));
    act(() => mockForkFlow.mock.calls[0][1].onError(validationRejection));

    expect(useAlertStore.getState().errorData).toEqual({
      title: "Could not duplicate the flow",
      list: [
        "Environment variable 'NODE_OPTIONS' is not allowed for security reasons",
      ],
    });
  });

  it("should_list_why_the_update_was_rejected", async () => {
    const user = userEvent.setup();
    render(<DuplicateFlowModal />);

    act(() => useFlowConflictStore.getState().openDialog());
    await user.click(await screen.findByTestId("confirm-overwrite-flow"));
    act(() => mockOverwriteFlow.mock.calls[0][1].onError(validationRejection));

    expect(useAlertStore.getState().errorData).toEqual({
      title: "The flow could not be updated.",
      list: [
        "Environment variable 'NODE_OPTIONS' is not allowed for security reasons",
      ],
    });
  });
});
