import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import useFlowStore from "@/stores/flowStore";
import type { AllNodeType, EdgeType } from "@/types/flow";
import ToolsComponent from "..";

jest.mock("@/components/common/genericIconComponent", () => {
  const Icon = () => null;
  return { __esModule: true, default: Icon, ForwardedIconComponent: Icon };
});

// The Tool Mode modal saves its table through handleOnNewValue on close; the
// stub saves the first action switched off.
jest.mock("@/modals/toolsModal", () => ({
  __esModule: true,
  default: ({
    rows,
    handleOnNewValue,
  }: {
    rows: { status: boolean }[];
    handleOnNewValue: (changes: { value: unknown }) => void;
  }) => (
    <button
      type="button"
      onClick={() =>
        handleOnNewValue({
          value: rows.map((r, i) => (i === 0 ? { ...r, status: false } : r)),
        })
      }
    >
      close actions with first unticked
    </button>
  ),
}));

const actions = [
  {
    name: "fetch_content",
    description: "",
    tags: ["fetch_content"],
    status: true,
  },
  { name: "fetch_text", description: "", tags: ["fetch_text"], status: true },
];

const flow = (catalogStatus: boolean) => ({
  nodes: [
    {
      id: "url-node",
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: { id: "url-node", type: "URLComponent", node: { template: {} } },
    },
    {
      id: "agent",
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id: "agent",
        type: "Agent",
        node: {
          template: {
            tool_catalog: {
              value: [
                {
                  id: "docs",
                  component_type: "URLComponent",
                  label: "Docs URL",
                  status: catalogStatus,
                  actions,
                },
              ],
            },
          },
        },
      },
    },
  ] as unknown as AllNodeType[],
  edges: [
    {
      id: "e",
      source: "url-node",
      target: "agent",
      data: { targetHandle: { fieldName: "tools" } },
    },
  ] as unknown as EdgeType[],
});

const renderTools = (handleOnNewValue = jest.fn()) =>
  render(
    <ToolsComponent
      id="tools"
      nodeId="url-node"
      value={actions}
      editNode={false}
      disabled={false}
      description=""
      title="URL"
      handleOnNewValue={handleOnNewValue}
    />,
  );

describe("ToolsComponent notes for catalog copies (LE-3684 AC 11)", () => {
  it("should_name_the_agent_row_and_turn_the_action_off_there", async () => {
    const user = userEvent.setup();
    act(() => useFlowStore.setState(flow(true)));
    const handleOnNewValue = jest.fn();
    renderTools(handleOnNewValue);

    await user.click(
      screen.getByRole("button", { name: "close actions with first unticked" }),
    );

    expect(handleOnNewValue).toHaveBeenCalledTimes(1);
    expect(
      screen.getByText("fetch_content is still on in Docs URL."),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Turn off in Docs URL" }),
    );

    const agent = useFlowStore.getState().nodes.find((n) => n.id === "agent");
    const row = agent?.data.node?.template.tool_catalog.value[0];
    expect(row.actions.map((a: { status: boolean }) => a.status)).toEqual([
      false,
      true,
    ]);
    expect(
      screen.queryByText("fetch_content is still on in Docs URL."),
    ).not.toBeInTheDocument();
  });

  it("should_stay_quiet_when_the_agent_row_is_switched_off", async () => {
    const user = userEvent.setup();
    act(() => useFlowStore.setState(flow(false)));
    renderTools();

    await user.click(
      screen.getByRole("button", { name: "close actions with first unticked" }),
    );

    expect(screen.queryByText(/is still on in/)).not.toBeInTheDocument();
  });
});
