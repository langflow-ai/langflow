import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AxiosError, AxiosHeaders } from "axios";
import type { ReactNode } from "react";
import type { StoreApi, UseBoundStore } from "zustand";
import { TooltipProvider } from "@/components/ui/tooltip";
import { api } from "@/controllers/API/api";
import type {
  ComponentExecution,
  ComponentRunRecord,
  RunSummary,
} from "@/controllers/API/queries/run-inspection";
import useFlowStore from "@/stores/flowStore";
import { useRunInspectionStore } from "@/stores/runInspectionStore";
import { useUtilityStore } from "@/stores/utilityStore";
import type { NodeDataType } from "@/types/flow";
import RunDataTab from "../components/RunData/RunDataTab";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn() },
}));

jest.mock("@/stores/flowStore", () => {
  const { create } = jest.requireActual("zustand");
  return {
    __esModule: true,
    default: create(() => ({ currentFlow: null })),
  };
});

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => <span data-icon={name} />,
  ForwardedIconComponent: ({ name }: { name: string }) => (
    <span data-icon={name} />
  ),
}));

const mockFlowStore = useFlowStore as unknown as UseBoundStore<
  StoreApi<{ currentFlow: { updated_at?: string } | null }>
>;
const mockGet = jest.mocked(api.get);

const RUN_A = "11111111-1111-4111-8111-111111111111";
const RUN_B = "22222222-2222-4222-8222-222222222222";

const runSummary = (runId: string, startedAt: string): RunSummary => ({
  run_id: runId,
  status: "ok",
  started_at: startedAt,
  ended_at: startedAt,
  latency_ms: 1200,
  session_id: null,
  component_ids: [],
  trigger_event_id: null,
});

const empty = { value: null, annotations: [] };

const build = (
  overrides: Partial<ComponentExecution> = {},
): ComponentExecution => ({
  execution: 1,
  status: "ok",
  started_at: "2026-12-09T10:00:00Z",
  ended_at: "2026-12-09T10:00:01Z",
  latency_ms: 42,
  error: empty,
  inputs: { value: { input_value: "hi" }, annotations: [] },
  outputs: { value: { message: { text: "hello" } }, annotations: [] },
  outputs_recorded: true,
  logs: { value: [], annotations: [] },
  ...overrides,
});

const recorded = (
  runId: string,
  componentId: string,
  executions: ComponentExecution[],
  executionCount = executions.length,
): ComponentRunRecord => ({
  run_id: runId,
  flow_id: "flow-1",
  component_id: componentId,
  run: {
    status: "ok",
    started_at: "2026-12-09T10:00:00Z",
    ended_at: "2026-12-09T10:00:05Z",
  },
  state: "recorded",
  resolved_by: "attribute",
  execution_count: executionCount,
  executions,
});

const nodeData = (
  id = "Parser-ab12c",
  overrides: Partial<NodeDataType["node"]> = {},
): NodeDataType =>
  ({
    id,
    type: "Parser",
    node: {
      display_name: "Parser",
      template: {
        _type: "Component",
        code: { display_name: "Code" },
        input_value: { display_name: "Input" },
      },
      outputs: [{ name: "message", display_name: "Message" }],
      ...overrides,
    },
  }) as unknown as NodeDataType;

type RecordKey = `${string}|${string}|${number}`;
let runs: RunSummary[];
/** Runs on the second page of the run list. */
let olderRuns: RunSummary[];
let records: Map<RecordKey, ComponentRunRecord | AxiosError>;

function notFoundError(): AxiosError {
  return new AxiosError("Not found", "ERR_BAD_REQUEST", undefined, undefined, {
    status: 404,
    statusText: "Not Found",
    headers: {},
    config: { headers: new AxiosHeaders() },
    data: { detail: "Run not found" },
  });
}

function setRecord(
  runId: string,
  componentId: string,
  execution: number,
  record: ComponentRunRecord | AxiosError,
) {
  records.set(`${runId}|${componentId}|${execution}`, record);
}

function renderTab(data: NodeDataType = nodeData()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const wrap = (node: ReactNode) => (
    <QueryClientProvider client={client}>
      <TooltipProvider>{node}</TooltipProvider>
    </QueryClientProvider>
  );
  const view = render(wrap(<RunDataTab data={data} />));
  return {
    ...view,
    rerenderWith: (next: NodeDataType) =>
      view.rerender(wrap(<RunDataTab data={next} key={next.id} />)),
  };
}

function lastRecordCall() {
  const calls = mockGet.mock.calls.filter(([url]) =>
    String(url).includes("/components/"),
  );
  return calls[calls.length - 1];
}

beforeEach(() => {
  mockGet.mockReset();
  runs = [runSummary(RUN_A, "2026-12-09T10:00:00Z")];
  olderRuns = [];
  records = new Map();
  mockGet.mockImplementation(async (url: string, config?: unknown) => {
    const params = (config as { params?: Record<string, unknown> })?.params;
    const match = /\/runs\/([^/]+)\/components\/([^/]+)$/.exec(url);
    if (!match) {
      if (params?.before) {
        return {
          data: {
            runs: olderRuns,
            next_before: null,
            next_before_run_id: null,
          },
        };
      }
      const last = runs[runs.length - 1];
      const more = olderRuns.length > 0 && last;
      return {
        data: {
          runs,
          next_before: more ? last.started_at : null,
          next_before_run_id: more ? last.run_id : null,
        },
      };
    }
    const key: RecordKey = `${decodeURIComponent(match[1])}|${decodeURIComponent(
      match[2],
    )}|${Number(params?.execution)}`;
    const record = records.get(key);
    if (record instanceof AxiosError) throw record;
    if (!record) {
      return {
        data: {
          run_id: match[1],
          flow_id: "flow-1",
          component_id: match[2],
          run: null,
          state: "run_not_found",
          resolved_by: null,
          execution_count: 0,
          executions: [],
        },
      };
    }
    return { data: record };
  });
  useUtilityStore.setState({ nativeTracingEnabled: true });
  mockFlowStore.setState({
    currentFlow: { updated_at: "2026-12-01T00:00:00Z" },
  });
  useRunInspectionStore.setState({
    flowId: "flow-1",
    selection: { mode: "latest" },
    liveRun: null,
    executionByComponent: {},
    panelTab: "runData",
  });
});

afterEach(() => {
  jest.useRealTimers();
});

describe("RunDataTab", () => {
  it("shows the recorded inputs and one tree per output for the latest run", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [build()]),
    );

    renderTab();

    expect(await screen.findByTestId("run-data-record")).toBeInTheDocument();
    expect(screen.getByTestId("run-data-component")).toHaveTextContent(
      "Parser",
    );
    expect(screen.getByTestId("run-data-component")).toHaveTextContent("ab12c");
    expect(screen.getByTestId("run-data-inputs-tree")).toHaveTextContent(
      '"hi"',
    );
    const output = screen.getByTestId("run-data-output-message");
    expect(output).toHaveTextContent("Message");
    expect(output).toHaveTextContent("text");
    expect(lastRecordCall()?.[1]).toEqual({
      params: { flow_id: "flow-1", execution: 1 },
    });
  });

  it("marks a recorded empty value as empty", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({ inputs: { value: { input_value: "" }, annotations: [] } }),
      ]),
    );

    renderTab();

    const inputs = await screen.findByTestId("run-data-inputs-tree");
    expect(within(inputs).getByTestId("structured-value-empty")).toBeVisible();
  });

  it("lists node fields and declared outputs the run did not record", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({
          inputs: { value: { input_value: "hi" }, annotations: [] },
          outputs: { value: {}, annotations: [] },
        }),
      ]),
    );

    renderTab(
      nodeData("Parser-ab12c", {
        template: {
          _type: "Component",
          code: { display_name: "Code" },
          input_value: { display_name: "Input" },
          separator: { display_name: "Separator" },
        },
      } as unknown as Partial<NodeDataType["node"]>),
    );

    const notRecorded = await screen.findByTestId("run-data-not-recorded");
    expect(notRecorded).toHaveTextContent("Not recorded in this run (1)");
    expect(notRecorded).toHaveTextContent("Separator");
    expect(notRecorded).not.toHaveTextContent("Code");
    expect(screen.getByTestId("run-data-not-produced")).toHaveTextContent(
      "Not produced in this run (1)",
    );
    expect(screen.getByTestId("run-data-no-outputs")).toBeInTheDocument();
  });

  it("says when the run ended before the component reported a result", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({
          status: "unset",
          outputs: { value: null, annotations: [] },
          outputs_recorded: false,
        }),
      ]),
    );

    renderTab();

    expect(
      await screen.findByTestId("run-data-outputs-not-recorded"),
    ).toHaveTextContent(
      "The run ended before this component reported a result.",
    );
    expect(screen.queryByTestId("run-data-not-produced")).toBeNull();
  });

  it("shows the error text of a failed build", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({
          status: "error",
          error: { value: "ValueError: bad input", annotations: [] },
        }),
      ]),
    );

    renderTab();

    expect(await screen.findByTestId("run-data-error-text")).toHaveTextContent(
      "ValueError: bad input",
    );
  });

  it("shows the error section with a Redacted badge when the error text is masked", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({
          status: "error",
          error: { value: null, annotations: [{ path: [], kind: "redacted" }] },
        }),
      ]),
    );

    renderTab();

    const error = await screen.findByTestId("run-data-error-text");
    expect(error).toHaveTextContent("Redacted");
    expect(error.querySelector("pre")).toBeNull();
  });

  it("shows a shortened error with a Truncated badge and the original length", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({
          status: "error",
          error: {
            value: "ValueError: bad",
            annotations: [
              { path: [], kind: "truncated", original_length: 9000 },
            ],
          },
        }),
      ]),
    );

    renderTab();

    const error = await screen.findByTestId("run-data-error-text");
    expect(error).toHaveTextContent("9000");
    expect(error).toHaveTextContent("ValueError: bad");
  });

  it("shows a Redacted badge without the value and a Truncated badge with the length", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({
          inputs: {
            value: { api_key: null, input_value: "abc" },
            annotations: [
              { path: ["api_key"], kind: "redacted" },
              {
                path: ["input_value"],
                kind: "truncated",
                original_length: 9000,
              },
            ],
          },
        }),
      ]),
    );

    renderTab();

    const inputs = await screen.findByTestId("run-data-inputs-tree");
    expect(
      within(inputs).getByTestId("structured-value-redacted"),
    ).toBeVisible();
    expect(
      within(inputs).getByTestId("structured-value-truncated"),
    ).toHaveTextContent("9000");
  });

  it("lists likely causes when the component did not run", async () => {
    setRecord(RUN_A, "Parser-ab12c", 1, {
      ...recorded(RUN_A, "Parser-ab12c", []),
      state: "not_executed",
      execution_count: 0,
    });

    renderTab();

    const message = await screen.findByTestId("run-data-not-executed");
    expect(message).toHaveTextContent("Did not run in this run");
    expect(message).toHaveTextContent("A branch skipped this component.");
    expect(message).toHaveTextContent("The component is frozen");
    expect(message).toHaveTextContent("outside a partial run");
    expect(screen.queryByTestId("run-data-may-be-newer")).toBeNull();
  });

  it("says the component may be newer when the flow changed after the run", async () => {
    mockFlowStore.setState({
      currentFlow: { updated_at: "2026-12-09T11:00:00Z" },
    });
    setRecord(RUN_A, "Parser-ab12c", 1, {
      ...recorded(RUN_A, "Parser-ab12c", []),
      state: "not_executed",
      execution_count: 0,
    });

    renderTab();

    expect(
      await screen.findByTestId("run-data-may-be-newer"),
    ).toHaveTextContent("This component may be newer than the run.");
  });

  it("shows Run in progress while the canvas run builds, without asking for the record", async () => {
    useRunInspectionStore.setState({
      liveRun: { runId: RUN_B, settledAt: null },
    });

    renderTab();

    expect(await screen.findByTestId("run-data-in-progress")).toHaveTextContent(
      "Run in progress",
    );
    expect(lastRecordCall()).toBeUndefined();
  });

  it("keeps showing Run in progress while a finished run's record is written, then shows it", async () => {
    useRunInspectionStore.setState({
      liveRun: { runId: RUN_B, settledAt: Date.now() },
    });

    renderTab();

    expect(
      await screen.findByTestId("run-data-in-progress"),
    ).toBeInTheDocument();

    setRecord(
      RUN_B,
      "Parser-ab12c",
      1,
      recorded(RUN_B, "Parser-ab12c", [build()]),
    );

    expect(
      await screen.findByTestId("run-data-record", undefined, {
        timeout: 3000,
      }),
    ).toBeInTheDocument();
  });

  it("offers a retry once the record is still missing after the window", async () => {
    useRunInspectionStore.setState({
      liveRun: { runId: RUN_B, settledAt: Date.now() - 60_000 },
    });

    renderTab();

    const message = await screen.findByTestId("run-data-run-unavailable");
    expect(message).toHaveTextContent("Run data is not available yet");

    setRecord(
      RUN_B,
      "Parser-ab12c",
      1,
      recorded(RUN_B, "Parser-ab12c", [build()]),
    );
    await userEvent.click(screen.getByTestId("run-data-retry"));

    expect(await screen.findByTestId("run-data-record")).toBeInTheDocument();
  });

  it("says when run recording is off and asks the server for nothing", () => {
    useUtilityStore.setState({ nativeTracingEnabled: false });

    renderTab();

    expect(screen.getByTestId("run-data-tracing-off")).toHaveTextContent(
      "Run recording is turned off on this server.",
    );
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("says when the flow has no runs yet", async () => {
    runs = [];

    renderTab();

    expect(await screen.findByTestId("run-data-no-runs")).toBeInTheDocument();
  });

  it("says when a pinned run does not belong to the flow", async () => {
    useRunInspectionStore.setState({
      selection: { mode: "pinned", runId: RUN_B },
    });
    setRecord(RUN_B, "Parser-ab12c", 1, notFoundError());

    renderTab();

    expect(
      await screen.findByTestId("run-data-run-not-in-flow"),
    ).toBeInTheDocument();
  });

  it("keeps the run when the builder selects another component", async () => {
    useRunInspectionStore.setState({
      selection: { mode: "pinned", runId: RUN_B },
    });
    setRecord(
      RUN_B,
      "Parser-ab12c",
      1,
      recorded(RUN_B, "Parser-ab12c", [build()]),
    );
    setRecord(
      RUN_B,
      "ChatOutput-xy9z0",
      1,
      recorded(RUN_B, "ChatOutput-xy9z0", [build()]),
    );

    const { rerenderWith } = renderTab();
    await screen.findByTestId("run-data-record");

    rerenderWith(
      nodeData("ChatOutput-xy9z0", { display_name: "Chat Output" } as Partial<
        NodeDataType["node"]
      >),
    );

    await waitFor(() =>
      expect(screen.getByTestId("run-data-component")).toHaveTextContent(
        "Chat Output",
      ),
    );
    await screen.findByTestId("run-data-record");
    expect(lastRecordCall()?.[0]).toMatch(
      new RegExp(`/runs/${RUN_B}/components/ChatOutput-xy9z0$`),
    );
  });

  it("keeps the component when the builder picks another run", async () => {
    runs = [
      runSummary(RUN_A, "2026-12-09T10:00:00Z"),
      runSummary(RUN_B, "2026-12-08T10:00:00Z"),
    ];
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [build()]),
    );
    setRecord(
      RUN_B,
      "Parser-ab12c",
      1,
      recorded(RUN_B, "Parser-ab12c", [
        build({ inputs: { value: { input_value: "older" }, annotations: [] } }),
      ]),
    );
    const user = userEvent.setup();

    renderTab();
    await screen.findByTestId("run-data-record");

    await user.click(screen.getByTestId("run-data-run-selector"));
    await user.click(await screen.findByTestId(`run-data-run-option-${RUN_B}`));

    expect(useRunInspectionStore.getState().selection).toEqual({
      mode: "pinned",
      runId: RUN_B,
    });
    await waitFor(() =>
      expect(screen.getByTestId("run-data-inputs-tree")).toHaveTextContent(
        '"older"',
      ),
    );
    expect(lastRecordCall()?.[0]).toMatch(
      new RegExp(`/runs/${RUN_B}/components/Parser-ab12c$`),
    );

    await user.click(screen.getByTestId("run-data-run-selector"));
    await user.click(await screen.findByTestId("run-data-run-option-latest"));

    expect(useRunInspectionStore.getState().selection).toEqual({
      mode: "latest",
    });
  });

  it("steps through the builds of a component that ran more than once", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [build()], 3),
    );
    setRecord(
      RUN_A,
      "Parser-ab12c",
      2,
      recorded(
        RUN_A,
        "Parser-ab12c",
        [
          build({
            execution: 2,
            inputs: { value: { input_value: "second" }, annotations: [] },
          }),
        ],
        3,
      ),
    );
    const user = userEvent.setup();

    renderTab();

    const selector = await screen.findByTestId("run-data-execution-selector");
    expect(selector).toHaveTextContent("Execution 1 of 3");
    expect(screen.getByTestId("run-data-previous-execution")).toBeDisabled();

    await user.click(screen.getByTestId("run-data-next-execution"));

    await waitFor(() =>
      expect(
        screen.getByTestId("run-data-execution-selector"),
      ).toHaveTextContent("Execution 2 of 3"),
    );
    expect(screen.getByTestId("run-data-inputs-tree")).toHaveTextContent(
      '"second"',
    );
    expect(lastRecordCall()?.[1]).toEqual({
      params: { flow_id: "flow-1", execution: 2 },
    });
  });

  it("moves back to the last build when the shown build does not exist", async () => {
    useRunInspectionStore.setState({
      executionByComponent: { "Parser-ab12c": 5 },
    });
    setRecord(RUN_A, "Parser-ab12c", 5, recorded(RUN_A, "Parser-ab12c", [], 2));
    setRecord(
      RUN_A,
      "Parser-ab12c",
      2,
      recorded(RUN_A, "Parser-ab12c", [build({ execution: 2 })], 2),
    );

    renderTab();

    expect(
      await screen.findByTestId("run-data-execution-selector"),
    ).toHaveTextContent("Execution 2 of 2");
  });

  it("shows JSON text as a tree with a raw text toggle", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({
          inputs: {
            value: { event_payload: '{"order_id": 7}' },
            annotations: [],
          },
        }),
      ]),
    );
    const user = userEvent.setup();

    renderTab();

    const inputs = await screen.findByTestId("run-data-inputs-tree");
    expect(inputs).toHaveTextContent("event_payload Object 1 field");
    expect(inputs).not.toHaveTextContent("order_id");

    await user.click(screen.getByTestId("run-data-raw-text-toggle"));

    expect(screen.getByTestId("run-data-inputs-tree")).toHaveTextContent(
      '"{\\"order_id\\": 7}"',
    );
    expect(screen.getByTestId("run-data-raw-text-toggle")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("shows mask text inside JSON text as Redacted, not as data", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [
        build({
          inputs: {
            value: { event_payload: '{"token": "[REDACTED]", "order_id": 7}' },
            annotations: [],
          },
        }),
      ]),
    );
    const user = userEvent.setup();

    renderTab();

    const inputs = await screen.findByTestId("run-data-inputs-tree");
    await user.click(within(inputs).getByText("event_payload"));
    expect(
      within(screen.getByTestId("run-data-inputs-tree")).getByTestId(
        "structured-value-redacted",
      ),
    ).toBeVisible();
    expect(screen.getByTestId("run-data-inputs-tree")).not.toHaveTextContent(
      "[REDACTED]",
    );
  });

  it("opens the same view in a wide dialog", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [build()]),
    );
    const user = userEvent.setup();

    renderTab();
    await screen.findByTestId("run-data-record");

    await user.click(screen.getByTestId("run-data-expand"));

    const dialog = await screen.findByTestId("run-data-dialog");
    expect(dialog).toHaveTextContent("Run data: Parser");
    expect(
      within(dialog).getByTestId("run-data-dialog-inputs-tree"),
    ).toHaveTextContent('"hi"');
  });

  it("closes the dialog and the run menu on Escape without unselecting the component", async () => {
    setRecord(
      RUN_A,
      "Parser-ab12c",
      1,
      recorded(RUN_A, "Parser-ab12c", [build()]),
    );
    // Stands in for the canvas hotkey that unselects every component on
    // Escape: it listens on the document in the bubble phase.
    const canvasEscape = jest.fn();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") canvasEscape();
    };
    document.addEventListener("keydown", onKeyDown);
    const user = userEvent.setup();

    try {
      renderTab();
      await screen.findByTestId("run-data-record");

      const expand = screen.getByTestId("run-data-expand");
      await user.click(expand);
      await screen.findByTestId("run-data-dialog");
      await user.keyboard("{Escape}");
      await waitFor(() =>
        expect(screen.queryByTestId("run-data-dialog")).toBeNull(),
      );
      await waitFor(() => expect(expand).toHaveFocus());

      const selector = screen.getByTestId("run-data-run-selector");
      await user.click(selector);
      await screen.findByTestId("run-data-run-menu");
      await user.keyboard("{Escape}");
      await waitFor(() =>
        expect(screen.queryByTestId("run-data-run-menu")).toBeNull(),
      );
      await waitFor(() => expect(selector).toHaveFocus());

      expect(canvasEscape).not.toHaveBeenCalled();
    } finally {
      document.removeEventListener("keydown", onKeyDown);
    }
  });

  it("loads older runs into the selector", async () => {
    olderRuns = [runSummary(RUN_B, "2026-11-02T10:00:00Z")];
    const user = userEvent.setup();

    renderTab();
    await user.click(await screen.findByTestId("run-data-run-selector"));
    expect(
      await screen.findByTestId(`run-data-run-option-${RUN_A}`),
    ).toBeInTheDocument();
    expect(screen.queryByTestId(`run-data-run-option-${RUN_B}`)).toBeNull();

    await user.click(await screen.findByTestId("run-data-load-older-runs"));

    expect(
      await screen.findByTestId(`run-data-run-option-${RUN_B}`),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("run-data-load-older-runs")).toBeNull();
  });
});
