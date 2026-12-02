import { act, fireEvent, render, screen } from "@testing-library/react";
import { type ComponentProps, useState } from "react";
import { MemoryRouter } from "react-router-dom";
import type { HookBinding, ProjectTypeType } from "@/pages/MainPage/entities";
import type { FlowType } from "@/types/flow";
import { editorDraft } from "../editor-draft";
import HarnessPage from "../harness-page";
import slotContracts from "./slot-contracts";

const mockPatch = jest.fn();
jest.mock("../components/local-tool-review", () => ({
  LocalToolReview: () => <div data-testid="local-tool-review-panel" />,
}));
const packReference = {
  project_id: "pack",
  expected_type: "tool-pack",
  revision: "reviewed-pack",
};
jest.mock("../components/tool-pack-picker", () => ({
  HarnessReturn: () => null,
  ToolPackPicker: ({ onChange }: { onChange: (refs: unknown[]) => void }) => (
    <button data-testid="select-pack" onClick={() => onChange([packReference])}>
      Select pack
    </button>
  ),
}));

// The report workbench has its own API/reader integration suite.
jest.mock("../components/harness-reports", () => ({
  HarnessReports: () => <div data-testid="reports-panel" />,
}));
const mockSuccess = jest.fn();
const mockError = jest.fn();
let projectTypes: ProjectTypeType[] | undefined;
let isLoading = false;
let projectFlows: FlowType[] | undefined;
let isLoadingFlows = false;
let isFlowsError = false;
const mockRefetchFlows = jest.fn();
let mockPending = false;
let mockRealNumericControls = false;
const instructionsBinding = {
  flow_id: "source",
  node_id: "terminal",
  output_name: "instructions",
  revision: "reviewed",
};
const contextBinding = {
  ...instructionsBinding,
  flow_id: "context-source",
  output_name: "context",
  timeout_seconds: 5,
};
const compactionBinding = {
  ...instructionsBinding,
  flow_id: "compaction-source",
  output_name: "result",
  timeout_seconds: 2.5,
  trigger_tokens: 2400,
};
const permissionBinding = {
  ...instructionsBinding,
  flow_id: "permission-source",
  output_name: "permission",
  timeout_seconds: 2.5,
};
const loopBinding = {
  ...instructionsBinding,
  flow_id: "loop-source",
  output_name: "last_message",
};
const hookBinding: HookBinding = {
  flow_id: "hook-source",
  node_id: "hook",
  output_name: "decision",
  revision: "reviewed",
  on_event: "before_tool_call",
};
jest.mock("../components/hook-flow-picker", () => ({
  HookFlowPicker: ({
    value,
    onChange,
  }: {
    value: HookBinding[];
    onChange: (next: HookBinding[]) => void;
  }) => (
    <>
      <button
        data-testid="bind-hook"
        onClick={() => onChange([...value, hookBinding])}
      >
        Add hook
      </button>
      <button data-testid="remove-hooks" onClick={() => onChange([])}>
        Remove hooks
      </button>
      <button
        data-testid="invalidate-hook"
        onClick={() => onChange([{ ...hookBinding, timeout_seconds: NaN }])}
      >
        Invalid timeout
      </button>
    </>
  ),
}));

jest.mock("../components/instructions-flow-picker", () => ({
  HarnessFlowPicker: ({
    value,
    onChange,
    fieldName,
    initialConfig,
  }: {
    value?: unknown;
    onChange: (value: unknown) => void;
    fieldName: string;
    initialConfig?: unknown;
  }) => {
    const pickers: Record<string, [string, unknown]> = {
      context_strategy: ["bind-context", contextBinding],
      compaction: ["bind-compaction", compactionBinding],
      tool_policy: ["bind-permission", permissionBinding],
      agentic_loop: ["bind-loop", loopBinding],
    };
    const [testId, binding] = pickers[fieldName] ?? [
      "bind-instructions",
      instructionsBinding,
    ];
    return (
      <>
        <button
          type="button"
          data-testid={testId}
          data-initial-config={JSON.stringify(initialConfig)}
          onClick={() => onChange(value ? undefined : binding)}
        >
          {value ? "Unbind" : "Bind"}
        </button>
        {fieldName === "tool_policy" && (
          <>
            <button
              data-testid="invalidate-permission"
              onClick={() =>
                onChange({ ...permissionBinding, timeout_seconds: NaN })
              }
            >
              Invalid permission timeout
            </button>
          </>
        )}
        {fieldName === "context_strategy" && (
          <>
            <button
              data-testid="invalidate-context"
              onClick={() =>
                onChange({ ...contextBinding, timeout_seconds: NaN })
              }
            >
              Invalid context timeout
            </button>
          </>
        )}
        {fieldName === "compaction" && (
          <>
            <button
              data-testid="invalidate-compaction-threshold"
              onClick={() =>
                onChange({ ...compactionBinding, trigger_tokens: 1.5 })
              }
            >
              Invalid threshold
            </button>
            <button
              data-testid="invalidate-compaction-timeout"
              onClick={() =>
                onChange({ ...compactionBinding, timeout_seconds: NaN })
              }
            >
              Invalid timeout
            </button>
          </>
        )}
      </>
    );
  },
}));

jest.mock("@/controllers/API/queries/folders/use-get-project-types", () => ({
  useGetProjectTypesQuery: () => ({ data: projectTypes, isLoading }),
}));

jest.mock("@/controllers/API/queries/folders/use-get-project-flows", () => ({
  useGetProjectFlowsQuery: () => ({
    data: projectFlows,
    isLoading: isLoadingFlows,
    isError: isFlowsError,
    refetch: mockRefetchFlows,
  }),
}));

let mockPatchOptions:
  | { onSuccess?: (result: unknown, variables: unknown) => void }
  | undefined;
jest.mock("@/controllers/API/queries/folders/use-patch-folders", () => ({
  usePatchFolders: (options?: typeof mockPatchOptions) => {
    mockPatchOptions = options;
    return { mutate: mockPatch, isPending: mockPending };
  },
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => <div data-testid={`icon-${name}`} />,
}));

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ setSuccessData: mockSuccess, setErrorData: mockError }),
}));

jest.mock("@/customization/components/custom-parameter", () => ({
  getCustomParameterTitle: ({ title }: { title: string }) => (
    <span>{title}</span>
  ),
}));

// The field renderer and the flow picker have their own tests. Here they stand in as plain
// controls so what gets checked is this page's own behaviour: what it renders and what it sends.
jest.mock("@/components/core/parameterRenderComponent", () => ({
  ParameterRenderComponent: ({
    name,
    nodeId,
    templateValue,
    handleOnNewValue,
    disabled,
  }: {
    name: string;
    nodeId: string;
    templateValue: unknown;
    handleOnNewValue: (changes: { value: unknown }) => void;
    disabled: boolean;
  }) => {
    if (mockRealNumericControls && name === "context_turns") {
      const IntComponent = jest.requireActual(
        "@/components/core/parameterRenderComponent/components/intComponent",
      ).default;
      return (
        <IntComponent
          name={name}
          nodeId={nodeId}
          id={`input-${name}`}
          value={templateValue}
          rangeSpec={{ min: 1, max: 10000, step: 1 }}
          disabled={disabled}
          handleOnNewValue={handleOnNewValue}
        />
      );
    }
    return (
      <>
        <input
          data-testid={`input-${name}`}
          value={String(templateValue ?? "")}
          onChange={(event) => handleOnNewValue({ value: event.target.value })}
        />
        <span data-testid={`nodeid-${name}`}>{nodeId}</span>
      </>
    );
  },
}));

jest.mock("../components/project-flow-picker", () => ({
  ...jest.requireActual("../components/project-flow-picker"),
  ProjectFlowPicker: ({
    flows,
    value,
    onChange,
    emptyTitle,
  }: {
    flows: { id: string }[];
    value: string[];
    onChange: (picked: string[]) => void;
    emptyTitle?: string;
  }) => (
    <button
      type="button"
      data-testid="flow-picker"
      data-empty-title={emptyTitle}
      data-flows={flows.length}
      data-flow-ids={flows.map((flow) => flow.id).join(",")}
      data-value={value.join(",")}
      onClick={() => onChange([...value, "f2"])}
    />
  ),
}));

const HARNESS: ProjectTypeType = {
  panels: ["agent", "reports", "local-tool-review"],
  name: "agent-harness",
  display_name: "Agent Harness",
  icon: "Bot",
  description: "An agent built from the flows in this project.",
  template: {
    system_prompt: {
      name: "system_prompt",
      flow_contract: slotContracts.system_prompt,
      display_name: "Instructions",
      type: "str",
      multiline: true,
      section: "Instructions",
      value: "You are a helpful assistant",
    },
    model: {
      name: "model",
      display_name: "Model",
      type: "model",
      section: "Model",
      value: "",
    },
    tools: {
      name: "tools",
      display_name: "Tools",
      type: "str",
      list: true,
      section: "Tools",
      renders: "project_flows",
      value: [],
    },
    n_messages: {
      name: "n_messages",
      display_name: "Memory",
      type: "int",
      section: "Runtime",
      value: 100,
    },
  },
};

it("keeps unpublished contract controls out of the form and summary", () => {
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        hooks: {
          name: "hooks",
          flow_contract: slotContracts.hooks,
          display_name: "Hooks",
          type: "str",
          section: "Runtime",
          show: false,
          value: [],
          renders: "hook_flows",
        },
      },
    },
  ];
  renderPage();
  expect(screen.queryByTestId("harness-field-hooks")).not.toBeInTheDocument();
  expect(screen.queryByText("Hooks")).not.toBeInTheDocument();
});

const FLOWS: ProjectTypeType = {
  name: "flows",
  display_name: "Flows",
  icon: "Folders",
  description: "A plain project.",
  template: {},
};

const defaultProps = {
  projectId: "project-1",
  projectType: "agent-harness",
};

const renderPage = (props: Partial<ComponentProps<typeof HarnessPage>> = {}) =>
  render(<HarnessPage {...defaultProps} {...props} />, {
    wrapper: MemoryRouter,
  });

it("selects panels from a plugin declaration instead of its type name", () => {
  const plugin = { ...HARNESS, name: "support-desk", panels: ["reports"] };
  projectTypes = [plugin];
  const { rerender } = renderPage({ projectType: plugin.name });
  expect(screen.getByTestId("reports-panel")).toBeInTheDocument();
  expect(
    screen.queryByTestId("local-tool-review-panel"),
  ).not.toBeInTheDocument();
  expect(screen.queryByText("Agent flow")).not.toBeInTheDocument();
  projectTypes = [{ ...plugin, panels: ["agent", "local-tool-review"] }];
  rerender(<HarnessPage {...defaultProps} projectType={plugin.name} />);
  expect(screen.queryByTestId("reports-panel")).not.toBeInTheDocument();
  expect(screen.getByTestId("local-tool-review-panel")).toBeInTheDocument();
  expect(screen.getByText("Agent flow")).toBeInTheDocument();
});

it("renders a declared panel when the project has no form fields", () => {
  const plugin = { ...FLOWS, name: "document-library", panels: ["reports"] };
  projectTypes = [plugin];
  renderPage({ projectType: plugin.name });
  expect(screen.getByTestId("reports-panel")).toBeInTheDocument();
  expect(
    screen.queryByTestId("local-tool-review-panel"),
  ).not.toBeInTheDocument();
});

it("summarizes a Skill Pack without claiming that callable flows are missing", () => {
  projectTypes = [
    {
      name: "skill-pack",
      display_name: "Skill Pack",
      icon: "BookOpen",
      description: "Reusable skills",
      template: {
        skills: {
          name: "skills",
          display_name: "Skills",
          type: "list",
          value: [],
          renders: "skill_definitions",
        },
      },
    },
  ];
  renderPage({ projectType: "skill-pack", projectConfig: { skills: [] } });
  expect(screen.getByTestId("harness-summary-detail-skills")).toHaveTextContent(
    "0",
  );
  expect(
    screen.queryByTestId("harness-summary-tools-empty"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByTestId("harness-summary-model-empty"),
  ).not.toBeInTheDocument();
});

it("renders a tool pack's exports without an agent target or model requirement", () => {
  const pack = {
    name: "tool-pack",
    display_name: "Tool Pack",
    icon: "Package",
    description: "Reusable tools supplied by this project.",
    template: {
      tools: {
        ...HARNESS.template.tools,
        section: "Exported tools",
        display_name: "Exported tools",
      },
    },
  };
  projectTypes = [FLOWS, HARNESS, pack];
  projectFlows = [agentFlow("callable-agent"), ...projectFlows!];
  renderPage({ projectType: "tool-pack" });
  expect(screen.getByText(pack.description)).toBeInTheDocument();
  expect(screen.getByTestId("flow-picker")).toHaveAttribute("data-flows", "3");
  expect(
    screen.queryByTestId("harness-summary-model-empty"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(
      "Choose the flow that receives these settings. Other flows keep their own configuration.",
    ),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("flow-picker"));
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch).toHaveBeenCalledWith(
    expect.objectContaining({
      data: expect.objectContaining({
        project_config: expect.objectContaining({ tools: ["f2"] }),
      }),
    }),
    expect.anything(),
  );
});

beforeEach(() => {
  mockPending = false;
  mockRealNumericControls = false;
  jest.clearAllMocks();
  // clearAllMocks keeps implementations, and two tests below give this one; reset so they
  // cannot leak into the tests that only read what it was called with.
  mockPatch.mockReset();
  projectTypes = [FLOWS, HARNESS];
  isLoading = false;
  projectFlows = [
    { id: "f1", name: "Search docs", description: "" } as FlowType,
    { id: "f2", name: "Send email", description: "" } as FlowType,
  ];
  isLoadingFlows = false;
  isFlowsError = false;
  // Unsaved edits outlive the page, so one test's edits must not open the next test's form.
  editorDraft.clear("project-1");
  editorDraft.clear("project-2");
});

describe("HarnessPage", () => {
  it("renders a field for every field the type declares", () => {
    renderPage();

    expect(
      screen.getByTestId("harness-field-system_prompt"),
    ).toBeInTheDocument();
    expect(screen.getByTestId("harness-field-n_messages")).toBeInTheDocument();
  });

  it("groups the fields into the sections the type declares", () => {
    renderPage();

    expect(screen.getByTestId("harness-section-Instructions")).toBeVisible();
    expect(screen.getByTestId("harness-section-Model")).toBeVisible();
    expect(screen.getByTestId("harness-section-Tools")).toBeVisible();
    expect(screen.getByTestId("harness-section-Runtime")).toBeVisible();
  });

  it("puts the two Runtime fields in one section rather than one each", () => {
    projectTypes = [
      {
        ...HARNESS,
        template: {
          ...HARNESS.template,
          compaction: {
            name: "compaction",
            flow_contract: slotContracts.compaction,
            display_name: "Compaction",
            type: "str",
            section: "Runtime",
            value: "off",
          },
        },
      },
    ];

    renderPage();

    const runtime = screen.getByTestId("harness-section-Runtime");
    expect(runtime).toContainElement(screen.getByTestId("input-n_messages"));
    expect(runtime).toContainElement(screen.getByTestId("input-compaction"));
  });

  it("renders the flow picker for the field that asks for it, not the field renderer", () => {
    renderPage();

    expect(screen.getByTestId("flow-picker")).toBeInTheDocument();
    expect(screen.queryByTestId("input-tools")).not.toBeInTheDocument();
  });

  it("hands the project's flows to the picker", () => {
    renderPage();

    expect(screen.getByTestId("flow-picker")).toHaveAttribute(
      "data-flows",
      "2",
    );
  });

  it("starts from the type's defaults when the project has no config", () => {
    renderPage();

    expect(screen.getByTestId("input-system_prompt")).toHaveValue(
      "You are a helpful assistant",
    );
  });

  it("shows the saved config in preference to the defaults", () => {
    renderPage({ projectConfig: { system_prompt: "Be terse" } });

    expect(screen.getByTestId("input-system_prompt")).toHaveValue("Be terse");
  });

  it("still renders a field the saved config has never heard of", () => {
    renderPage({ projectConfig: { system_prompt: "Be terse" } });

    expect(screen.getByTestId("input-n_messages")).toHaveValue("100");
  });

  it("cannot be saved until something changes", () => {
    renderPage();

    expect(screen.getByTestId("harness-save-btn")).toBeDisabled();
  });

  it("says so when there are unsaved changes", () => {
    renderPage();

    expect(screen.queryByTestId("harness-unsaved")).not.toBeInTheDocument();

    fireEvent.change(screen.getByTestId("input-system_prompt"), {
      target: { value: "Be terse" },
    });

    expect(screen.getByTestId("harness-unsaved")).toBeInTheDocument();
  });

  it("saves the whole config, not only the edited field", () => {
    renderPage();

    fireEvent.change(screen.getByTestId("input-system_prompt"), {
      target: { value: "Be terse" },
    });
    fireEvent.click(screen.getByTestId("harness-save-btn"));

    expect(mockPatch).toHaveBeenCalledTimes(1);
    const [payload] = mockPatch.mock.calls[0];
    expect(payload.folderId).toBe("project-1");
    expect(payload.data.project_config).toEqual({
      system_prompt: "Be terse",
      model: "",
      tools: [],
      n_messages: 100,
    });
  });

  it("says how many flows the save reached, not just that it saved", () => {
    mockPatch.mockImplementation((_payload, handlers) =>
      handlers.onSuccess({ flows_updated: 2 }),
    );
    renderPage();

    fireEvent.change(screen.getByTestId("input-system_prompt"), {
      target: { value: "Be terse" },
    });
    fireEvent.click(screen.getByTestId("harness-save-btn"));

    expect(mockSuccess).toHaveBeenCalledWith({
      title: "Saved, and applied to 2 flows",
    });
  });

  it("just says saved when the form reached no flow", () => {
    mockPatch.mockImplementation((_payload, handlers) =>
      handlers.onSuccess({ flows_updated: 0 }),
    );
    renderPage();

    fireEvent.change(screen.getByTestId("input-system_prompt"), {
      target: { value: "Be terse" },
    });
    fireEvent.click(screen.getByTestId("harness-save-btn"));

    expect(mockSuccess).toHaveBeenCalledWith({ title: "Project saved" });
  });

  it("keeps the saved values on screen until the saved config arrives", () => {
    mockPatch.mockImplementation((_payload, handlers) =>
      handlers.onSuccess({ flows_updated: 1 }),
    );
    const projectConfig = { system_prompt: "Be brief" };
    const view = renderPage({ projectConfig });

    fireEvent.change(screen.getByTestId("input-system_prompt"), {
      target: { value: "Be terse" },
    });
    fireEvent.click(screen.getByTestId("harness-save-btn"));
    expect(screen.getByTestId("input-system_prompt")).toHaveValue("Be terse");

    view.rerender(
      <HarnessPage
        {...defaultProps}
        projectConfig={{ system_prompt: "Be terse" }}
      />,
    );
    expect(screen.getByTestId("input-system_prompt")).toHaveValue("Be terse");
    expect(screen.queryByTestId("harness-unsaved")).not.toBeInTheDocument();
  });

  it("saves the picked flows as the tools field", () => {
    renderPage();

    fireEvent.click(screen.getByTestId("flow-picker"));
    fireEvent.click(screen.getByTestId("harness-save-btn"));

    expect(mockPatch.mock.calls[0][0].data.project_config.tools).toEqual([
      "f2",
    ]);
  });

  it("sends only the config, so saving the form cannot rename the project", () => {
    renderPage();

    fireEvent.change(screen.getByTestId("input-system_prompt"), {
      target: { value: "Be terse" },
    });
    fireEvent.click(screen.getByTestId("harness-save-btn"));

    expect(Object.keys(mockPatch.mock.calls[0][0].data)).toEqual([
      "project_config",
    ]);
  });

  it("gives the widgets no node id, since no canvas node is behind this form", () => {
    renderPage();

    expect(screen.getByTestId("nodeid-system_prompt")).toHaveTextContent("");
  });

  it("summarises the harness alongside the form", () => {
    renderPage({ projectConfig: { tools: ["f1"] } });

    expect(screen.getByTestId("harness-summary")).toBeInTheDocument();
    expect(screen.getByTestId("harness-summary-tool-f1")).toBeInTheDocument();
  });

  it("keeps long free text out of the summary rows", () => {
    renderPage();

    expect(
      screen.queryByTestId("harness-summary-detail-system_prompt"),
    ).not.toBeInTheDocument();
    expect(
      screen.getByTestId("harness-summary-detail-n_messages"),
    ).toHaveTextContent("100");
  });

  it("says so when the type has no form rather than showing an empty page", () => {
    renderPage({ projectType: "flows" });

    expect(
      screen.getByText("This project type has nothing to configure."),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("harness-save-btn")).not.toBeInTheDocument();
  });

  it("says so when the server does not know the project's type", () => {
    renderPage({ projectType: "something-else" });

    expect(screen.queryByTestId("harness-save-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("input-system_prompt")).not.toBeInTheDocument();
  });

  it("does not render a stale empty form while the types are loading", () => {
    projectTypes = undefined;
    isLoading = true;

    renderPage();

    expect(screen.getByTestId("harness-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("harness-save-btn")).not.toBeInTheDocument();
  });
});

const agentFlow = (id: string, role = "workflow") =>
  ({
    id,
    name: `Agent ${id}`,
    flow_type: role,
    data: {
      nodes: [{ id: `Agent-${id}`, data: { type: "Agent" } }],
      edges: [],
    },
  }) as unknown as FlowType;

it("saves the unique agent and excludes it from the tools picker", () => {
  projectFlows = [agentFlow("main"), ...projectFlows!];
  renderPage();
  expect(screen.getByTestId("harness-agent-picker")).toHaveTextContent(
    "Agent main",
  );
  expect(screen.getByTestId("flow-picker")).toHaveAttribute("data-flows", "2");
  fireEvent.change(screen.getByTestId("input-system_prompt"), {
    target: { value: "New instructions" },
  });
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.calls[0][0].data.project_config.agent_flow_id).toBe(
    "main",
  );
});

it("requires a choice when multiple agent flows are available", () => {
  projectFlows = [agentFlow("one"), agentFlow("two")];
  renderPage();
  fireEvent.change(screen.getByTestId("input-system_prompt"), {
    target: { value: "New instructions" },
  });
  expect(screen.getByTestId("harness-save-btn")).toBeDisabled();
});

it("uses the A2A marked flow as a default but respects a saved choice", () => {
  projectFlows = [agentFlow("marked", "agent"), agentFlow("chosen")];
  const { unmount } = renderPage();
  expect(screen.getByTestId("harness-agent-picker")).toHaveTextContent(
    "Agent marked",
  );
  unmount();
  renderPage({ projectConfig: { agent_flow_id: "chosen" } });
  expect(screen.getByTestId("harness-agent-picker")).toHaveTextContent(
    "Agent chosen",
  );
});

it("requires replacing a saved agent that is no longer available", () => {
  projectFlows = [agentFlow("available")];
  renderPage({ projectConfig: { agent_flow_id: "moved" } });
  fireEvent.change(screen.getByTestId("input-system_prompt"), {
    target: { value: "New instructions" },
  });
  expect(
    screen.getByText(/selected agent is no longer available/i),
  ).toBeVisible();
  expect(screen.getByTestId("harness-save-btn")).toBeDisabled();
});

it("shows canvas protection and restore results above the summary after saving", () => {
  mockPatch.mockImplementation((_payload, handlers) =>
    handlers.onSuccess({
      flows_updated: 1,
      fields_skipped: 2,
      flows_locked: 1,
      restore_version_ids: { main: "version" },
    }),
  );
  renderPage();
  fireEvent.change(screen.getByTestId("input-system_prompt"), {
    target: { value: "New instructions" },
  });
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  const result = screen.getByTestId("harness-save-result");
  expect(result).toHaveTextContent(/2.*canvas/i);
  expect(result).toHaveTextContent(/locked/i);
  expect(result).toHaveTextContent(/restore point/i);
  // First in the side column, where Save was clicked, not below the summary.
  expect(
    result.compareDocumentPosition(screen.getByTestId("harness-summary")),
  ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
});

it("shows the server's actionable validation error", () => {
  mockPatch.mockImplementation((_payload, handlers) =>
    handlers.onError({
      response: {
        data: {
          detail:
            "Flow 'Search' needs an exposed input before it can be used as a tool.",
        },
      },
    }),
  );
  renderPage();
  fireEvent.change(screen.getByTestId("input-system_prompt"), {
    target: { value: "New instructions" },
  });
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(JSON.stringify(mockError.mock.calls)).toContain(
    "needs an exposed input",
  );
});

it("offers a retry instead of treating a failed flow query as an empty project", () => {
  projectFlows = undefined;
  isFlowsError = true;
  renderPage();
  expect(screen.getByRole("alert")).toHaveTextContent(/could not load/i);
  expect(screen.queryByTestId("harness-save-btn")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(mockRefetchFlows).toHaveBeenCalledTimes(1);
});

it("saves an Instructions binding separately from the preserved form value", () => {
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        system_prompt: {
          ...HARNESS.template.system_prompt,
          supports_flow_binding: true,
          renders: "long_text",
        },
      },
    },
  ];
  projectFlows = [agentFlow("main")];
  renderPage({ projectConfig: { system_prompt: "Saved form instructions" } });
  fireEvent.click(screen.getByTestId("bind-instructions"));
  expect(
    screen.queryByTestId("long-text-system_prompt"),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.calls[0][0].data.project_config).toMatchObject({
    system_prompt: "Saved form instructions",
    flow_bindings: { system_prompt: instructionsBinding },
  });
});

it("removes a saved binding and re-enables its preserved form value", () => {
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        system_prompt: {
          ...HARNESS.template.system_prompt,
          supports_flow_binding: true,
          renders: "long_text",
        },
      },
    },
  ];
  projectFlows = [agentFlow("main")];
  renderPage({
    projectConfig: {
      system_prompt: "Saved form instructions",
      flow_bindings: { system_prompt: instructionsBinding },
    },
  });
  fireEvent.click(screen.getByTestId("bind-instructions"));
  expect(screen.getByTestId("long-text-system_prompt")).toBeEnabled();
  expect(screen.getByTestId("long-text-system_prompt")).toHaveValue(
    "Saved form instructions",
  );
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.calls[0][0].data.project_config.flow_bindings).toEqual(
    {},
  );
});

it("keeps flows bound to Instructions or Hooks out of the tools picker", () => {
  enableHookFields();
  projectFlows = [
    agentFlow("main"),
    { id: "f1", name: "Search docs", description: "" } as FlowType,
    { id: "source", name: "Instructions", description: "" } as FlowType,
    { id: "hook-source", name: "Hook", description: "" } as FlowType,
  ];
  renderPage({
    projectConfig: { flow_bindings: { system_prompt: instructionsBinding } },
  });
  fireEvent.click(screen.getByTestId("bind-hook"));
  expect(screen.getByTestId("flow-picker")).toHaveAttribute("data-flows", "1");
});

const hookFlow: FlowType = {
  id: "hook-source",
  name: "Hook",
  description: "",
  data: {
    nodes: [],
    edges: [],
    viewport: { x: 0, y: 0, zoom: 1 },
    harness_contract: { slot: "Hook", field_name: "hooks" },
  },
};

it("offers a flow made for a harness slot as a tool once no slot binds it", () => {
  projectFlows = [
    agentFlow("main"),
    { id: "f1", name: "Search docs", description: "" } as FlowType,
    hookFlow,
  ];
  renderPage();
  expect(screen.getByTestId("flow-picker")).toHaveAttribute(
    "data-flow-ids",
    "f1,hook-source",
  );
});

it("lists a saved tool as selected even when a harness slot made or binds it", () => {
  projectFlows = [
    agentFlow("main"),
    { id: "f1", name: "Search docs", description: "" } as FlowType,
    { id: "source", name: "Instructions", description: "" } as FlowType,
    hookFlow,
  ];
  renderPage({
    projectConfig: {
      tools: ["source", "hook-source"],
      flow_bindings: { system_prompt: instructionsBinding },
    },
  });
  const picker = screen.getByTestId("flow-picker");
  expect(picker).toHaveAttribute("data-flow-ids", "f1,source,hook-source");
  expect(picker).toHaveAttribute("data-value", "source,hook-source");
});

it("tells the tools picker when the project's only flows have another job", () => {
  projectFlows = [agentFlow("main")];
  const view = renderPage();
  expect(screen.getByTestId("flow-picker")).toHaveAttribute(
    "data-empty-title",
    "No other flows to use as tools yet",
  );
  projectFlows = [];
  view.rerender(<HarnessPage {...defaultProps} />);
  expect(screen.getByTestId("flow-picker")).not.toHaveAttribute(
    "data-empty-title",
  );
});

it("keeps a switched-off slot flow listed until the save", () => {
  projectFlows = [agentFlow("main"), hookFlow];
  editorDraft.keep("project-1", { tools: [] });
  renderPage({ projectConfig: { tools: ["hook-source"] } });
  const picker = screen.getByTestId("flow-picker");
  expect(picker).toHaveAttribute("data-flow-ids", "hook-source");
  expect(picker).toHaveAttribute("data-value", "");
});

it("restores a kept draft and leaves none behind once the save succeeds", () => {
  editorDraft.keep("project-1", {
    system_prompt: "Unsaved research instructions",
    n_messages: 25,
    flow_bindings: { system_prompt: instructionsBinding },
  });
  projectFlows = [agentFlow("main")];
  mockPatch.mockImplementation((variables, handlers) => {
    mockPatchOptions?.onSuccess?.({ flows_updated: 1 }, variables);
    handlers.onSuccess({ flows_updated: 1 });
  });
  const first = renderPage();
  expect(screen.getByTestId("input-n_messages")).toHaveValue("25");
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.calls[0][0].data.project_config).toMatchObject({
    system_prompt: "Unsaved research instructions",
    n_messages: 25,
    flow_bindings: { system_prompt: instructionsBinding },
  });
  first.unmount();
  renderPage();
  expect(screen.getByTestId("input-n_messages")).not.toHaveValue("25");
  expect(screen.queryByTestId("harness-unsaved")).not.toBeInTheDocument();
});

it("keeps unsaved edits when the form closes without saving, as on a tab switch", () => {
  projectFlows = [agentFlow("main")];
  const first = renderPage();
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "31" },
  });
  first.unmount();
  renderPage();
  expect(screen.getByTestId("input-n_messages")).toHaveValue("31");
  expect(screen.getByTestId("harness-unsaved")).toBeInTheDocument();
});

it("asks before the page unloads while edits are unsaved", () => {
  renderPage();
  const unload = () => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };
  expect(unload()).toBe(false);
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "31" },
  });
  expect(unload()).toBe(true);
});

it("keeps the last edit when the form remounts in one render, as when the project gets its first flow", () => {
  projectFlows = [agentFlow("main")];
  let fillProject = () => {};
  const Home = () => {
    const [empty, setEmpty] = useState(true);
    fillProject = () => setEmpty(false);
    const form = <HarnessPage key="project-1" {...defaultProps} />;
    return empty ? <section>{form}</section> : <div>{form}</div>;
  };
  render(<Home />, { wrapper: MemoryRouter });
  for (const value of ["3", "31"])
    fireEvent.change(screen.getByTestId("input-n_messages"), {
      target: { value },
    });
  act(() => fillProject());
  expect(screen.getByTestId("input-n_messages")).toHaveValue("31");
});

it("leaves no draft behind when a save lands after the form closed", () => {
  projectFlows = [agentFlow("main")];
  const first = renderPage();
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "31" },
  });
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  first.unmount();
  act(() =>
    mockPatchOptions?.onSuccess?.(
      { flows_updated: 1 },
      mockPatch.mock.lastCall[0],
    ),
  );
  renderPage({ projectConfig: { n_messages: 40 } });
  expect(screen.getByTestId("input-n_messages")).toHaveValue("40");
  expect(screen.queryByTestId("harness-unsaved")).not.toBeInTheDocument();
});

it("keeps a choice field with no options closed", () => {
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        compaction: {
          name: "compaction",
          display_name: "Compaction",
          value: "",
          section: "Runtime",
          option_labels: {},
        },
      },
    },
  ];
  renderPage();
  expect(screen.getByTestId("harness-choice-compaction")).toBeDisabled();
});

const enableHookFields = () => {
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        system_prompt: {
          ...HARNESS.template.system_prompt,
          supports_flow_binding: true,
          renders: "long_text",
        },
        hooks: {
          name: "hooks",
          flow_contract: slotContracts.hooks,
          display_name: "Hooks",
          section: "Hooks",
          renders: "hook_flows",
          value: [],
        },
      },
    },
  ];
  projectFlows = [agentFlow("main")];
};

it("edits Hook and Instructions bindings together and summarizes the hook count", () => {
  enableHookFields();
  renderPage({
    projectConfig: { flow_bindings: { system_prompt: instructionsBinding } },
  });
  fireEvent.click(screen.getByTestId("bind-hook"));
  expect(screen.getByText("1 hook")).toBeVisible();
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config.flow_bindings).toEqual({
    system_prompt: instructionsBinding,
    hooks: [hookBinding],
  });
  fireEvent.click(screen.getByTestId("bind-instructions"));
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config.flow_bindings).toEqual({
    hooks: [hookBinding],
  });
  fireEvent.click(screen.getByTestId("bind-instructions"));
  fireEvent.click(screen.getByTestId("remove-hooks"));
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config.flow_bindings).toEqual({
    system_prompt: instructionsBinding,
    hooks: [],
  });
});

it("keeps the Hook editor draft while visiting the source canvas", () => {
  enableHookFields();
  const first = renderPage({
    projectConfig: { flow_bindings: { system_prompt: instructionsBinding } },
  });
  fireEvent.click(screen.getByTestId("bind-hook"));
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "27" },
  });
  first.unmount();
  renderPage();
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config).toMatchObject({
    n_messages: "27",
    flow_bindings: { system_prompt: instructionsBinding, hooks: [hookBinding] },
  });
});

it("blocks a save with an invalid Hook timeout and recovers when it is removed", () => {
  enableHookFields();
  renderPage();
  fireEvent.click(screen.getByTestId("invalidate-hook"));
  expect(screen.getByTestId("harness-save-btn")).toBeDisabled();
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("remove-hooks"));
  expect(screen.getByTestId("harness-save-btn")).toBeEnabled();
});

const enableContextFields = () => {
  enableHookFields();
  const type = projectTypes![0];
  projectTypes = [
    {
      ...type,
      template: {
        ...type.template,
        context_strategy: {
          name: "context_strategy",
          flow_contract: slotContracts.context_strategy,
          display_name: "Context preparation",
          section: "Runtime",
          value: "recent_turns",
          option_labels: {
            all: "All loaded messages",
            recent_turns: "Recent complete turns",
          },
          supports_flow_binding: true,
        },
        context_turns: {
          name: "context_turns",
          display_name: "Recent turns",
          section: "Runtime",
          value: 3,
          type: "int",
          show_when: { context_strategy: "recent_turns" },
        },
      },
    },
  ];
  projectFlows!.push({
    id: "context-source",
    name: "Evidence context",
    description: "",
  } as FlowType);
};

const enableCompactionFields = () => {
  enableContextFields();
  const type = projectTypes![0];
  projectTypes = [
    {
      ...type,
      template: {
        ...type.template,
        compaction: {
          name: "compaction",
          flow_contract: slotContracts.compaction,
          display_name: "Compaction",
          section: "Runtime",
          value: "summarize",
          option_labels: { off: "Off", summarize: "Summarize older messages" },
          supports_flow_binding: true,
        },
        compaction_trigger_tokens: {
          name: "compaction_trigger_tokens",
          display_name: "Token threshold",
          section: "Runtime",
          value: 2400,
          type: "int",
          show_when: { compaction: "summarize" },
        },
        compaction_keep_messages: {
          name: "compaction_keep_messages",
          display_name: "Keep recent messages",
          section: "Runtime",
          value: 3,
          type: "int",
          show_when: { compaction: "summarize" },
        },
      },
    },
  ];
  projectFlows!.push({
    id: "compaction-source",
    name: "Evidence compaction",
    description: "",
  } as FlowType);
};

const enablePermissionFields = () => {
  enableCompactionFields();
  const type = projectTypes![0];
  projectTypes = [
    {
      ...type,
      template: {
        ...type.template,
        tool_policy: {
          name: "tool_policy",
          flow_contract: slotContracts.tool_policy,
          display_name: "Permissions",
          section: "Runtime",
          value: "deny",
          option_labels: {
            tool_defaults: "Use tool settings",
            ask: "Ask before each call",
            deny: "Block all tools",
          },
          supports_flow_binding: true,
        },
      },
    },
  ];
  projectFlows!.push({
    id: "permission-source",
    name: "Review research tools",
    description: "",
  } as FlowType);
};

it("runs the built-in loop until a loop flow is bound, then names that flow", () => {
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        max_iterations: {
          ...HARNESS.template.n_messages,
          name: "max_iterations",
          display_name: "Agent iterations per run",
          value: 60,
        },
        agentic_loop: {
          name: "agentic_loop",
          flow_contract: slotContracts.agentic_loop,
          display_name: "Loop",
          type: "str",
          section: "Loop",
          renders: "loop_flow",
          supports_flow_binding: true,
          value: "",
        },
      },
    },
  ];
  projectFlows!.push({
    id: "loop-source",
    name: "Research loop",
    description: "",
  } as FlowType);
  renderPage();
  const field = screen.getByTestId("harness-field-agentic_loop");
  const summary = screen.getByTestId("harness-summary-detail-agentic_loop");
  expect(field).toHaveTextContent("The agent uses its built-in loop");
  expect(summary).toHaveTextContent("Built-in");
  // The baseline's While Loop cap starts above the Agent's iteration limit.
  expect(screen.getByTestId("bind-loop")).toHaveAttribute(
    "data-initial-config",
    JSON.stringify({ max_iterations: 60 }),
  );

  fireEvent.click(screen.getByTestId("bind-loop"));
  expect(field).not.toHaveTextContent("The agent uses its built-in loop");
  expect(summary).toHaveTextContent("Research loop · flow");
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config.flow_bindings).toEqual({
    agentic_loop: loopBinding,
  });

  fireEvent.click(screen.getByTestId("bind-loop"));
  expect(summary).toHaveTextContent("Built-in");
});

it("creates Permissions from the current policy and restores that policy when unbound", () => {
  enablePermissionFields();
  renderPage();
  expect(screen.getByTestId("bind-permission")).toHaveAttribute(
    "data-initial-config",
    JSON.stringify({ tool_policy: "deny" }),
  );
  fireEvent.click(screen.getByTestId("bind-permission"));
  expect(
    screen.queryByTestId("harness-choice-tool_policy"),
  ).not.toBeInTheDocument();
  expect(
    screen.getByTestId("harness-summary-detail-tool_policy"),
  ).toHaveTextContent("Review research tools · flow");
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config).toMatchObject({
    tool_policy: "deny",
    flow_bindings: { tool_policy: permissionBinding },
  });
  fireEvent.click(screen.getByTestId("bind-permission"));
  expect(screen.getByTestId("harness-choice-tool_policy")).toHaveTextContent(
    "Block all tools",
  );
});

it("retains five bindings and form edits across the permission canvas round trip", () => {
  enablePermissionFields();
  const projectConfig = {
    flow_bindings: {
      system_prompt: instructionsBinding,
      context_strategy: contextBinding,
      compaction: compactionBinding,
      hooks: [hookBinding],
    },
  };
  const first = renderPage({ projectConfig });
  fireEvent.click(screen.getByTestId("bind-permission"));
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "27" },
  });
  first.unmount();
  renderPage({ projectConfig });
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config).toMatchObject({
    n_messages: "27",
    flow_bindings: {
      ...projectConfig.flow_bindings,
      tool_policy: permissionBinding,
    },
  });
});

it("blocks a save with invalid permission timeout while retaining other bindings", () => {
  enablePermissionFields();
  renderPage({
    projectConfig: {
      flow_bindings: {
        context_strategy: contextBinding,
        compaction: compactionBinding,
        hooks: [hookBinding],
      },
    },
  });
  fireEvent.click(screen.getByTestId("invalidate-permission"));
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "27" },
  });
  expect(screen.getByTestId("harness-save-btn")).toBeDisabled();
  expect(mockPatch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("bind-permission"));
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(
    mockPatch.mock.lastCall[0].data.project_config.flow_bindings,
  ).toMatchObject({
    context_strategy: contextBinding,
    compaction: compactionBinding,
    hooks: [hookBinding],
  });
});

it("creates Compaction from current settings and restores scalar controls when unbound", () => {
  enableCompactionFields();
  renderPage();
  expect(screen.getByTestId("bind-compaction")).toHaveAttribute(
    "data-initial-config",
    JSON.stringify({
      compaction_trigger_tokens: 2400,
      compaction_keep_messages: 3,
    }),
  );
  fireEvent.click(screen.getByTestId("bind-compaction"));
  expect(
    screen.queryByTestId("input-compaction_trigger_tokens"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByTestId("input-compaction_keep_messages"),
  ).not.toBeInTheDocument();
  expect(
    screen.getByTestId("harness-summary-detail-compaction"),
  ).toHaveTextContent("Evidence compaction · flow");
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config).toMatchObject({
    compaction: "summarize",
    compaction_trigger_tokens: 2400,
    compaction_keep_messages: 3,
    flow_bindings: { compaction: compactionBinding },
  });
  fireEvent.click(screen.getByTestId("bind-compaction"));
  expect(screen.getByTestId("input-compaction_keep_messages")).toHaveValue("3");
});

it("keeps all four bindings and other edits through the Compaction canvas round trip", () => {
  enableCompactionFields();
  const projectConfig = {
    flow_bindings: {
      system_prompt: instructionsBinding,
      context_strategy: contextBinding,
      hooks: [hookBinding],
    },
  };
  const first = renderPage({ projectConfig });
  fireEvent.click(screen.getByTestId("bind-compaction"));
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "27" },
  });
  first.unmount();
  renderPage({ projectConfig });
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config).toMatchObject({
    n_messages: "27",
    flow_bindings: {
      ...projectConfig.flow_bindings,
      compaction: compactionBinding,
    },
  });
});

it.each(["threshold", "timeout"])(
  "blocks an invalid Compaction %s without discarding other bindings",
  (setting) => {
    enableCompactionFields();
    renderPage({ projectConfig: { flow_bindings: { hooks: [hookBinding] } } });
    fireEvent.click(screen.getByTestId(`invalidate-compaction-${setting}`));
    fireEvent.change(screen.getByTestId("input-n_messages"), {
      target: { value: "27" },
    });
    expect(screen.getByTestId("harness-save-btn")).toBeDisabled();
    fireEvent.click(screen.getByTestId("bind-compaction"));
    expect(screen.getByTestId("harness-save-btn")).toBeEnabled();
    fireEvent.click(screen.getByTestId("harness-save-btn"));
    expect(
      mockPatch.mock.lastCall[0].data.project_config.flow_bindings,
    ).toEqual({ hooks: [hookBinding] });
  },
);

it("replaces scalar Context controls, retains their values, and names the flow in the summary", () => {
  enableContextFields();
  renderPage();
  expect(screen.getByTestId("bind-context")).toHaveAttribute(
    "data-initial-config",
    JSON.stringify({ context_strategy: "recent_turns", context_turns: 3 }),
  );
  fireEvent.click(screen.getByTestId("bind-context"));
  expect(screen.queryByTestId("input-context_turns")).not.toBeInTheDocument();
  expect(
    screen.getByTestId("harness-summary-detail-context_strategy"),
  ).toHaveTextContent("Evidence context · flow");
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config).toMatchObject({
    context_strategy: "recent_turns",
    context_turns: 3,
    flow_bindings: { context_strategy: contextBinding },
  });
  fireEvent.click(screen.getByTestId("bind-context"));
  expect(screen.getByTestId("input-context_turns")).toHaveValue("3");
});

it("keeps all three binding kinds and other edits through the Context canvas round trip", () => {
  enableContextFields();
  const projectConfig = {
    flow_bindings: { system_prompt: instructionsBinding, hooks: [hookBinding] },
  };
  const first = renderPage({ projectConfig });
  fireEvent.click(screen.getByTestId("bind-context"));
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "27" },
  });
  first.unmount();
  renderPage({ projectConfig });
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config).toMatchObject({
    n_messages: "27",
    flow_bindings: {
      system_prompt: instructionsBinding,
      hooks: [hookBinding],
      context_strategy: contextBinding,
    },
  });
});

it("blocks an invalid Context timeout without discarding other bindings", () => {
  enableContextFields();
  renderPage({ projectConfig: { flow_bindings: { hooks: [hookBinding] } } });
  fireEvent.click(screen.getByTestId("invalidate-context"));
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "27" },
  });
  expect(screen.getByTestId("harness-save-btn")).toBeDisabled();
  fireEvent.click(screen.getByTestId("bind-context"));
  expect(screen.getByTestId("harness-save-btn")).toBeEnabled();
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config.flow_bindings).toEqual({
    hooks: [hookBinding],
  });
});

it("reveals mode settings and preserves them when a mode is turned off", () => {
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        compaction: {
          name: "compaction",
          flow_contract: slotContracts.compaction,
          value: "off",
          section: "Runtime",
        },
        compaction_trigger_tokens: {
          name: "compaction_trigger_tokens",
          display_name: "Summarize at estimated tokens",
          value: 8000,
          section: "Runtime",
          show_when: { compaction: "summarize" },
        },
      },
    },
  ];
  renderPage();
  expect(
    screen.queryByTestId("input-compaction_trigger_tokens"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText("Summarize at estimated tokens"),
  ).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("input-compaction"), {
    target: { value: "summarize" },
  });
  fireEvent.change(screen.getByTestId("input-compaction_trigger_tokens"), {
    target: { value: "6000" },
  });
  fireEvent.change(screen.getByTestId("input-compaction"), {
    target: { value: "off" },
  });
  expect(
    screen.queryByTestId("input-compaction_trigger_tokens"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText("Summarize at estimated tokens"),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.calls[0][0].data.project_config).toMatchObject({
    compaction: "off",
    compaction_trigger_tokens: "6000",
  });
  fireEvent.change(screen.getByTestId("input-compaction"), {
    target: { value: "summarize" },
  });
  expect(screen.getByTestId("input-compaction_trigger_tokens")).toHaveValue(
    "6000",
  );
});

it.each([
  [
    "context_strategy",
    "Context preparation",
    "recent_turns",
    "Recent complete turns",
  ],
  ["tool_policy", "Tool permissions", "ask", "Ask before each call"],
  ["tool_policy", "Tool permissions", "deny", "Block all tools"],
])(
  "saves %s as %s with readable choice labels",
  (field, label, value, choice) => {
    projectTypes = [
      {
        ...HARNESS,
        template: {
          ...HARNESS.template,
          [field]: {
            name: field,
            display_name: label,
            section: "Runtime",
            value,
            option_labels: {
              [value]: choice,
            },
          },
        },
      },
    ];
    renderPage();
    expect(screen.getByRole("combobox", { name: label })).toHaveTextContent(
      choice,
    );
    expect(screen.queryByText(value)).not.toBeInTheDocument();
    fireEvent.change(screen.getByTestId("input-system_prompt"), {
      target: { value: "Changed instructions" },
    });
    fireEvent.click(screen.getByTestId("harness-save-btn"));
    expect(mockPatch.mock.calls[0][0].data.project_config[field]).toBe(value);
  },
);

it("keeps positive numeric settings intact throughout a pending save", () => {
  mockRealNumericControls = true;
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        context_turns: {
          name: "context_turns",
          display_name: "Recent turns",
          type: "int",
          section: "Runtime",
          value: 6,
        },
      },
    },
  ];
  const view = renderPage();
  fireEvent.change(screen.getByTestId("input-system_prompt"), {
    target: { value: "Changed instructions" },
  });
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  mockPending = true;
  view.rerender(<HarnessPage {...defaultProps} />);
  expect(screen.getByTestId("input-context_turns")).toHaveValue("6");
  expect(screen.getByTestId("input-context_turns")).toBeDisabled();
  mockPending = false;
  view.rerender(<HarnessPage {...defaultProps} />);
  expect(screen.getByTestId("input-context_turns")).toHaveValue("6");
  expect(screen.getByTestId("input-context_turns")).toBeEnabled();
});

it("keeps local tools, bindings, and a reviewed pack through the project navigation round trip", () => {
  projectTypes = [
    {
      ...HARNESS,
      template: {
        ...HARNESS.template,
        tool_packs: {
          name: "tool_packs",
          display_name: "Tool packs",
          type: "str",
          list: true,
          section: "Tools",
          renders: "project_refs",
          references: "tool-pack",
          show: true,
          value: [],
        },
      },
    },
  ];
  projectFlows = [agentFlow("main"), ...projectFlows!];
  const projectConfig = {
    agent_flow_id: "main",
    tools: ["f2"],
    flow_bindings: { system_prompt: instructionsBinding },
  };
  const first = renderPage({ projectConfig });
  fireEvent.click(screen.getByTestId("select-pack"));
  fireEvent.change(screen.getByTestId("input-n_messages"), {
    target: { value: "27" },
  });
  first.unmount();
  renderPage({ projectConfig });
  expect(screen.getByText("1 tool pack")).toBeInTheDocument();
  expect(screen.queryByText("[object Object]")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("harness-save-btn"));
  expect(mockPatch.mock.lastCall[0].data.project_config).toMatchObject({
    ...projectConfig,
    n_messages: "27",
    tool_packs: [packReference],
  });
});

it.each(["future-widget", "constructor"])(
  "uses the ordinary field renderer for unknown widget %s",
  (renders) => {
    projectTypes = [
      {
        ...FLOWS,
        name: "support-desk",
        template: {
          team: {
            name: "team",
            display_name: "Team",
            type: "str",
            value: "Support",
            renders,
          },
        },
      },
    ];
    renderPage({ projectType: "support-desk" });
    fireEvent.change(screen.getByTestId("input-team"), {
      target: { value: "Triage" },
    });
    fireEvent.click(screen.getByTestId("harness-save-btn"));
    expect(mockPatch).toHaveBeenCalledWith(
      expect.objectContaining({
        data: expect.objectContaining({ project_config: { team: "Triage" } }),
      }),
      expect.anything(),
    );
  },
);

it("uses the declared text widget for a plugin's renamed field", () => {
  projectTypes = [
    {
      ...FLOWS,
      name: "support-desk",
      template: {
        briefing: {
          name: "briefing",
          display_name: "Briefing",
          type: "str",
          value: "Help clearly",
          renders: "long_text",
        },
      },
    },
  ];
  renderPage({ projectType: "support-desk" });
  expect(screen.getByRole("textbox", { name: "Briefing" })).toHaveValue(
    "Help clearly",
  );
  expect(screen.queryByTestId("input-briefing")).not.toBeInTheDocument();
});
