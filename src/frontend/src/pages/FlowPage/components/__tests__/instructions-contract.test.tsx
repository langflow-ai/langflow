import { act, render, screen } from "@testing-library/react";
import { HarnessFlowContract } from "../instructions-contract";

const post = jest.fn();
let searchParams = new URLSearchParams();
let state: { currentFlow: unknown; nodes: unknown[]; edges: unknown[] };
jest.mock("@/controllers/API/api", () => ({
  api: { post: (...args: unknown[]) => post(...args) },
}));
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (select: (state: unknown) => unknown) => select(state),
}));
jest.mock("react-router-dom", () => ({
  useSearchParams: () => [searchParams],
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => (
    <a href={to}>{children}</a>
  ),
}));
const tick = () =>
  act(async () => {
    jest.advanceTimersByTime(450);
  });
beforeEach(() => {
  jest.useFakeTimers();
  post.mockReset();
  searchParams = new URLSearchParams();
  state = {
    currentFlow: {
      id: "flow",
      folder_id: "project",
      data: { harness_contract: { slot: "Instructions" } },
    },
    nodes: [{ id: "output", data: {} }],
    edges: [],
  };
});
afterEach(() => {
  jest.useRealTimers();
});

it("checks edits, reports an invalid output, and returns to the Instructions field", async () => {
  post.mockResolvedValue({ data: { valid: true, outputs: [{}] } });
  const { rerender } = render(<HarnessFlowContract />);
  await tick();
  expect(screen.getByRole("status")).toHaveTextContent("Text output ready");
  expect(screen.getByRole("link")).toHaveAttribute(
    "href",
    "/all/folder/project?tab=harness&field=system_prompt",
  );
  post.mockResolvedValue({ data: { valid: false, outputs: [] } });
  state.nodes = [];
  rerender(<HarnessFlowContract />);
  expect(screen.getByRole("status")).toHaveTextContent("Checking output");
  await tick();
  expect(screen.getByRole("status")).toHaveTextContent(
    "Output needs attention",
  );
});

it("ignores a response for a previous graph", async () => {
  let resolveOld: (data: unknown) => void;
  post.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveOld = resolve;
      }),
  );
  const { rerender } = render(<HarnessFlowContract />);
  await tick();
  state.nodes = [];
  post.mockResolvedValue({ data: { valid: false, outputs: [] } });
  rerender(<HarnessFlowContract />);
  await tick();
  await act(async () => {
    resolveOld!({ data: { valid: true, outputs: [{}] } });
  });
  expect(screen.getByRole("status")).toHaveTextContent(
    "Output needs attention",
  );
});

it("does not label a plain flow as a harness contract", async () => {
  state.currentFlow = { id: "plain", folder_id: "project", data: {} };
  render(<HarnessFlowContract />);
  await tick();
  expect(post).not.toHaveBeenCalled();
  expect(screen.queryByTestId("instructions-contract")).not.toBeInTheDocument();
});

it("validates Hook flows against the Hook contract and returns to that field", async () => {
  state.currentFlow = {
    id: "hook",
    folder_id: "project",
    data: { harness_contract: { slot: "Hook" } },
  };
  post.mockResolvedValue({ data: { valid: true, outputs: [{}] } });
  render(<HarnessFlowContract />);
  await tick();
  expect(post).toHaveBeenLastCalledWith(
    expect.stringContaining("/project/flow-outputs/validate"),
    expect.any(Object),
    expect.objectContaining({ params: { field_name: "hooks" } }),
  );
  expect(screen.getByRole("status")).toHaveTextContent("Decision output ready");
  expect(screen.getByRole("link")).toHaveAttribute(
    "href",
    "/all/folder/project?tab=harness&field=hooks",
  );
});

it("uses explicit return context for an unmarked flow and discards previous-slot validation", async () => {
  let resolveOld: (data: unknown) => void;
  post.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveOld = resolve;
      }),
  );
  state.currentFlow = { id: "flow", folder_id: "project", data: {} };
  searchParams = new URLSearchParams("harnessField=system_prompt");
  const { rerender } = render(<HarnessFlowContract />);
  await tick();
  searchParams = new URLSearchParams("harnessField=hooks");
  post.mockResolvedValue({ data: { valid: false, outputs: [] } });
  rerender(<HarnessFlowContract />);
  await tick();
  await act(async () => {
    resolveOld!({ data: { valid: true, outputs: [{}] } });
  });
  expect(screen.getByRole("status")).toHaveTextContent(
    "Decision output needs attention",
  );
});

it.each([true, false])(
  "validates Context from its marker or return URL (marker=%s)",
  async (marked) => {
    state.currentFlow = {
      id: "context",
      folder_id: "project",
      data: marked ? { harness_contract: { slot: "ContextManager" } } : {},
    };
    searchParams = new URLSearchParams(
      marked ? "" : "harnessField=context_strategy",
    );
    post.mockResolvedValue({ data: { valid: true, outputs: [{}] } });
    const { rerender } = render(<HarnessFlowContract />);
    await tick();
    expect(post).toHaveBeenLastCalledWith(
      expect.any(String),
      expect.any(Object),
      expect.objectContaining({ params: { field_name: "context_strategy" } }),
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Message output ready",
    );
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "/all/folder/project?tab=harness&field=context_strategy",
    );
    state.edges = [{ invalid: true }];
    post.mockResolvedValue({ data: { valid: false, outputs: [] } });
    rerender(<HarnessFlowContract />);
    await tick();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Message output needs attention",
    );
  },
);

it.each([true, false])(
  "validates Permissions from its marker or return URL (marker=%s)",
  async (marked) => {
    state.currentFlow = {
      id: "permission",
      folder_id: "project",
      data: marked ? { harness_contract: { slot: "PermissionGate" } } : {},
    };
    searchParams = new URLSearchParams(
      marked ? "" : "harnessField=tool_policy",
    );
    post.mockResolvedValue({ data: { valid: true, outputs: [{}] } });
    const { rerender } = render(<HarnessFlowContract />);
    await tick();
    expect(post).toHaveBeenLastCalledWith(
      expect.any(String),
      expect.any(Object),
      expect.objectContaining({ params: { field_name: "tool_policy" } }),
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Permission output ready",
    );
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "/all/folder/project?tab=harness&field=tool_policy",
    );
    expect(
      screen.getByText(/Human approval happens when the harness runs/),
    ).toBeInTheDocument();
    state.edges = [{ invalid: true }];
    post.mockResolvedValue({ data: { valid: false, outputs: [] } });
    rerender(<HarnessFlowContract />);
    await tick();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Permission output needs attention",
    );
  },
);

it.each([true, false])(
  "validates Compaction from its marker or return URL (marker=%s)",
  async (marked) => {
    state.currentFlow = {
      id: "compaction",
      folder_id: "project",
      data: marked ? { harness_contract: { slot: "Compactor" } } : {},
    };
    searchParams = new URLSearchParams(marked ? "" : "harnessField=compaction");
    post.mockResolvedValue({ data: { valid: true, outputs: [{}] } });
    const { rerender } = render(<HarnessFlowContract />);
    await tick();
    expect(post).toHaveBeenLastCalledWith(
      expect.any(String),
      expect.any(Object),
      expect.objectContaining({ params: { field_name: "compaction" } }),
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Compaction output ready",
    );
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "/all/folder/project?tab=harness&field=compaction",
    );
    expect(screen.getByText(/For a standalone preview/)).toBeInTheDocument();
    state.edges = [{ invalid: true }];
    post.mockResolvedValue({ data: { valid: false, outputs: [] } });
    rerender(<HarnessFlowContract />);
    await tick();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Compaction output needs attention",
    );
  },
);

it.each([true, false])(
  "validates a Loop flow from its marker or return URL (marker=%s)",
  async (marked) => {
    state.currentFlow = {
      id: "loop",
      folder_id: "project",
      data: marked ? { harness_contract: { slot: "AgenticLoop" } } : {},
    };
    searchParams = new URLSearchParams(
      marked ? "" : "harnessField=agentic_loop",
    );
    post.mockResolvedValue({ data: { valid: false, outputs: [] } });
    render(<HarnessFlowContract />);
    await tick();
    expect(post).toHaveBeenLastCalledWith(
      expect.any(String),
      expect.any(Object),
      expect.objectContaining({ params: { field_name: "agentic_loop" } }),
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Loop output needs attention",
    );
    expect(
      screen.getByText(/feed Execute Tool’s New Messages/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Return to Loop" }),
    ).toHaveAttribute(
      "href",
      "/all/folder/project?tab=harness&field=agentic_loop",
    );
  },
);
