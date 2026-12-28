import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AxiosError, type AxiosResponse } from "axios";
import { useState } from "react";
import useFlowStore from "@/stores/flowStore";
import { useTypesStore } from "@/stores/typesStore";
import type { AllNodeType, EdgeType } from "@/types/flow";
import type { CatalogRow } from "../tool-catalog.types";
import ToolCatalogComponent from "../tool-catalog-component";
import { action, row, toolComponent } from "./fixtures";

const mockMutateAsync = jest.fn();
jest.mock("@/controllers/API/queries/nodes/use-post-template-value", () => ({
  usePostTemplateValue: () => ({ mutateAsync: mockMutateAsync }),
}));
// The detail dialog has its own tests; here only which row it opens matters.
jest.mock("../components/tool-row-detail", () => ({
  ToolRowDetail: ({ row }: { row: CatalogRow }) => (
    <div role="dialog" aria-label={`detail ${row.label}`} />
  ),
}));

const onChange = jest.fn();

function Harness({ initial }: { initial: unknown }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      {/* The node's own field label, as NodeInputField renders it. */}
      <span id="agent-tool-catalog-label">Tool Catalog</span>
      <ToolCatalogComponent
        id="agent_tool_catalog"
        value={value}
        handleOnNewValue={(changes) => {
          onChange(changes);
          setValue(changes.value);
        }}
        nodeId="agent"
        nodeClass={toolComponent("Agent")}
        disabled={false}
        editNode={false}
        ariaLabelledBy="agent-tool-catalog-label"
      />
    </>
  );
}

const lastSaved = () => onChange.mock.calls.at(-1)?.[0].value as CatalogRow[];

const palette = {
  data_source: {
    URLComponent: toolComponent("URL"),
    APIRequest: toolComponent("API Request"),
  },
  utilities: { CalculatorComponent: toolComponent("Calculator") },
};

beforeAll(() => {
  Element.prototype.scrollIntoView = jest.fn();
});

beforeEach(() => {
  onChange.mockReset();
  mockMutateAsync.mockReset();
  useTypesStore.setState({
    data: palette,
    templates: {
      URLComponent: palette.data_source.URLComponent,
      APIRequest: palette.data_source.APIRequest,
      CalculatorComponent: palette.utilities.CalculatorComponent,
    },
  });
  useFlowStore.setState({
    nodes: [],
    edges: [],
    inspectionPanelVisible: false,
  });
});

describe("ToolCatalogComponent rows", () => {
  it("should_invite_adding_a_tool_when_the_agent_has_none", () => {
    render(<Harness initial={undefined} />);
    // The backend's "Tool Catalog" label is the only heading; no second one.
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Add tool" }),
    ).toBeInTheDocument();
    expect(
      screen.getByTestId("tool-catalog-agent_tool_catalog"),
    ).toHaveAccessibleName("Tool Catalog");
    expect(
      screen.getByText("No tools yet. Add one with +."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });

  it("should_show_name_counts_and_the_run_help_for_an_attached_tool", () => {
    render(
      <Harness
        initial={[
          row({
            actions: [action("fetch_content"), action("fetch_text", false)],
          }),
          row({ id: "row-2", label: "One", actions: [action("only")] }),
        ]}
      />,
    );
    expect(screen.getByText("2 actions · 1 on")).toBeInTheDocument();
    expect(screen.getByText("1 action · 1 on")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Turning an action off also blocks it in runs already in progress, including API runs of this flow.",
      ),
    ).toBeInTheDocument();
  });

  it("should_render_one_list_item_per_row_inside_a_scroll_box_for_many_tools", () => {
    const many = Array.from({ length: 25 }, (_, i) =>
      row({ id: `row-${i}`, label: `Tool ${i}` }),
    );
    render(<Harness initial={many} />);
    const list = screen.getByRole("list", { name: "Tool Catalog" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(25);
    expect(list).toHaveClass("max-h-[320px]", "overflow-y-auto");
  });

  it("should_truncate_a_long_unbroken_label_and_keep_it_in_the_title", () => {
    const longLabel = "x".repeat(300);
    render(<Harness initial={[row({ label: longLabel })]} />);
    const label = screen.getByTitle(longLabel);
    expect(label).toHaveClass("truncate");
    expect(label.closest("button")).toHaveClass("min-w-0");
  });

  it("should_keep_the_full_action_count_in_a_tooltip_when_an_unavailable_row_clips_it", () => {
    render(
      <Harness
        initial={[
          row({ component_type: "NoSuchComponent", actions: [action("a")] }),
        ]}
      />,
    );
    expect(screen.getByText("Unavailable")).toBeInTheDocument();
    const count = screen.getByText("1 action · 1 on");
    expect(count).toHaveClass("truncate");
    expect(count).toHaveAttribute("title", "1 action · 1 on");
  });

  it("should_turn_a_tool_off_and_remove_it", async () => {
    const user = userEvent.setup();
    render(
      <Harness initial={[row(), row({ id: "row-2", label: "Second" })]} />,
    );

    await user.click(screen.getByRole("switch", { name: "Enable URL" }));
    expect(lastSaved().find((r) => r.id === "row-1")?.status).toBe(false);

    await user.click(screen.getByRole("button", { name: "Remove Second" }));
    expect(lastSaved().map((r) => r.id)).toEqual(["row-1"]);
  });

  it("should_badge_a_tool_whose_component_is_missing_and_lock_its_switch", () => {
    render(
      <Harness
        initial={[
          row(),
          row({
            id: "ghost",
            label: "Ghost",
            component_type: "NoSuchComponent",
          }),
        ]}
      />,
    );
    const ghost = screen.getByTestId("tool-catalog-row-ghost");
    const badge = within(ghost).getByTitle(
      "Not available here: not installed or blocked by your admin.",
    );
    expect(badge).toHaveTextContent(
      "UnavailableNot available here: not installed or blocked by your admin.",
    );
    expect(within(ghost).getByRole("switch")).toBeDisabled();
    const ok = screen.getByTestId("tool-catalog-row-row-1");
    expect(within(ok).queryByText(/Unavailable/)).not.toBeInTheDocument();
    expect(within(ok).getByRole("switch")).toBeEnabled();
  });

  it("should_flag_a_row_and_option_whose_component_is_also_wired_into_the_agent", async () => {
    const user = userEvent.setup();
    act(() =>
      useFlowStore.setState({
        nodes: [
          {
            id: "url-node",
            type: "genericNode",
            position: { x: 0, y: 0 },
            data: {
              id: "url-node",
              type: "URLComponent",
              node: toolComponent("URL"),
            },
          } as unknown as AllNodeType,
        ],
        edges: [
          {
            id: "e",
            source: "url-node",
            target: "agent",
            data: { targetHandle: { fieldName: "tools" } },
          } as unknown as EdgeType,
        ],
      }),
    );
    render(<Harness initial={[row()]} />);
    expect(
      within(screen.getByTestId("tool-catalog-row-row-1")).getByText(
        "Already wired into this Agent",
      ),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Add tool" }));
    expect(
      within(screen.getByTestId("tool-catalog-option-URLComponent")).getByText(
        "Already wired into this Agent",
      ),
    ).toBeInTheDocument();
    expect(
      within(screen.getByTestId("tool-catalog-option-APIRequest")).queryByText(
        "Already wired into this Agent",
      ),
    ).not.toBeInTheDocument();
  });

  it("should_open_the_detail_of_the_clicked_row", async () => {
    const user = userEvent.setup();
    render(<Harness initial={[row({ label: "Docs" })]} />);
    await user.click(screen.getByRole("button", { name: /^Docs/ }));
    expect(
      screen.getByRole("dialog", { name: "detail Docs" }),
    ).toBeInTheDocument();
  });
});

describe("ToolCatalogComponent picker", () => {
  it("should_not_offer_the_agent_itself", async () => {
    const user = userEvent.setup();
    useTypesStore.setState({
      data: {
        ...palette,
        models_and_agents: { Agent: toolComponent("Agent") },
      },
    });
    render(<Harness initial={[]} />);
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    expect(
      screen.getByTestId("tool-catalog-option-URLComponent"),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId("tool-catalog-option-Agent"),
    ).not.toBeInTheDocument();
  });

  it("should_group_options_by_category_and_say_when_nothing_matches", async () => {
    const user = userEvent.setup();
    render(<Harness initial={[]} />);
    await user.click(screen.getByRole("button", { name: "Add tool" }));

    expect(screen.getByText("Data Sources")).toBeInTheDocument();
    expect(screen.getByText("Utilities")).toBeInTheDocument();

    await user.type(screen.getByRole("combobox"), "zzzqqq");
    expect(
      await screen.findByText("No tools match “zzzqqq”"),
    ).toBeInTheDocument();
  });

  it("should_attach_the_highlighted_tool_with_the_keyboard_and_close", async () => {
    const user = userEvent.setup();
    mockMutateAsync.mockResolvedValue({
      template: { tools_metadata: { value: [action("evaluate")] } },
    });
    render(<Harness initial={[]} />);
    await user.click(screen.getByRole("button", { name: "Add tool" }));

    await user.type(screen.getByRole("combobox"), "calcul");
    await user.keyboard("{Enter}");

    await waitFor(() => expect(lastSaved()).toHaveLength(1));
    expect(lastSaved()[0]).toMatchObject({
      component_type: "CalculatorComponent",
      label: "Calculator",
      status: true,
      actions: [action("evaluate")],
    });
    await waitFor(() =>
      expect(screen.queryByRole("combobox")).not.toBeInTheDocument(),
    );
    expect(screen.getByText("Calculator")).toBeInTheDocument();
  });

  it("should_show_the_refusal_inline_keep_the_picker_open_and_add_no_row", async () => {
    const user = userEvent.setup();
    mockMutateAsync.mockRejectedValue(
      new AxiosError("Request failed", "ERR", undefined, {}, {
        status: 400,
        data: { detail: "OPENAI_API_KEY is not set" },
        headers: {},
      } as unknown as AxiosResponse),
    );
    render(<Harness initial={[]} />);
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    await user.click(screen.getByTestId("tool-catalog-option-URLComponent"));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn't load URL's actions: OPENAI_API_KEY is not set",
    );
    expect(screen.getByRole("alert")).toHaveClass("[overflow-wrap:anywhere]");
    expect(screen.getByRole("combobox")).toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("should_say_tools_are_loading_before_the_palette_arrives", async () => {
    const user = userEvent.setup();
    useTypesStore.setState({ data: {}, templates: {} });
    render(<Harness initial={[]} />);
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    expect(screen.getByRole("status")).toHaveTextContent("Loading tools...");
  });
});

describe("ToolCatalogComponent picker layering on the canvas", () => {
  const renderOnNode = () =>
    render(
      <div data-testid="canvas-node">
        <Harness initial={[]} />
      </div>,
    );

  it("should_portal_the_picker_out_of_the_node_while_the_parameters_panel_is_open", async () => {
    const user = userEvent.setup();
    useFlowStore.setState({ inspectionPanelVisible: true });
    renderOnNode();
    const trigger = screen.getByRole("button", { name: "Add tool" });
    await user.click(trigger);

    const search = screen.getByRole("combobox");
    expect(screen.getByTestId("canvas-node")).not.toContainElement(search);
    expect(search).toHaveFocus();

    await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("combobox")).not.toBeInTheDocument(),
    );
    expect(trigger).toHaveFocus();
  });

  it("should_keep_the_picker_inside_the_node_when_the_parameters_panel_is_closed", async () => {
    const user = userEvent.setup();
    renderOnNode();
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    expect(screen.getByTestId("canvas-node")).toContainElement(
      screen.getByRole("combobox"),
    );
  });
});

describe("ToolCatalogComponent picker search ranking", () => {
  const described = (name: string, description: string) =>
    toolComponent(name, { description });
  // Each category is a separate group; the first group used to win the highlight.
  const searchPalette = {
    data_source: {
      SQLDatabase: described(
        "SQL Database",
        "Run queries against the current database and return each row.",
      ),
      WebSearch: described(
        "Web Search",
        "Search the web for a calculator or anything else.",
      ),
      APIRequest: described("API Request", "Send an HTTP request."),
    },
    processing: {
      StructuredOutput: described(
        "Structured Output",
        "Return structured data from the current model.",
      ),
    },
    utilities: {
      CalculatorComponent: described("Calculator", "Evaluate arithmetic."),
      CurrentDate: described(
        "Current Date",
        "Returns the current date and time in a selected timezone.",
      ),
      HTTPRequestTool: described("HTTP Request Tool", "Call any URL."),
    },
  };

  const optionTypes = () =>
    screen
      .getAllByRole("option")
      .map((o) =>
        o.getAttribute("data-testid")?.replace("tool-catalog-option-", ""),
      );

  const openAndSearch = async (query: string) => {
    const user = userEvent.setup();
    render(<Harness initial={[]} />);
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    if (query) await user.type(screen.getByRole("combobox"), query);
    return user;
  };

  beforeEach(() => {
    useTypesStore.setState({ data: searchPalette, templates: {} });
  });

  it("should_highlight_and_attach_current_date_first_when_searching_current_date", async () => {
    mockMutateAsync.mockResolvedValue({
      template: { tools_metadata: { value: [action("get_current_date")] } },
    });
    const user = await openAndSearch("current date");

    await waitFor(() => expect(optionTypes()[0]).toBe("CurrentDate"));
    expect(
      screen.getByTestId("tool-catalog-option-CurrentDate"),
    ).toHaveAttribute("aria-selected", "true");
    // A weak description match is not offered at all.
    expect(optionTypes()).not.toContain("SQLDatabase");

    await user.keyboard("{Enter}");
    await waitFor(() => expect(lastSaved()).toHaveLength(1));
    expect(lastSaved()[0]).toMatchObject({ component_type: "CurrentDate" });
  });

  it("should_rank_a_name_match_above_a_description_match_in_an_earlier_group", async () => {
    await openAndSearch("calculator");
    await waitFor(() =>
      expect(optionTypes()).toEqual(["CalculatorComponent", "WebSearch"]),
    );
    expect(
      screen.getByTestId("tool-catalog-option-CalculatorComponent"),
    ).toHaveAttribute("aria-selected", "true");
  });

  it("should_still_find_a_tool_by_its_description_alone", async () => {
    await openAndSearch("web for");
    await waitFor(() => expect(optionTypes()).toEqual(["WebSearch"]));
  });

  it("should_keep_category_order_for_equally_good_matches", async () => {
    await openAndSearch("request");
    await waitFor(() =>
      expect(optionTypes()).toEqual(["APIRequest", "HTTPRequestTool"]),
    );
  });

  it("should_group_by_category_in_order_with_no_query_and_after_clearing_one", async () => {
    const user = await openAndSearch("");
    const grouped = [
      "APIRequest",
      "SQLDatabase",
      "WebSearch",
      "StructuredOutput",
      "CalculatorComponent",
      "CurrentDate",
      "HTTPRequestTool",
    ];
    expect(optionTypes()).toEqual(grouped);
    const headings = () =>
      Array.from(document.querySelectorAll("[cmdk-group-heading]")).map(
        (h) => h.textContent,
      );
    expect(headings()).toEqual(["Data Sources", "Processing", "Utilities"]);

    await user.type(screen.getByRole("combobox"), "calc");
    await waitFor(() => expect(headings()).toEqual([]));
    await user.clear(screen.getByRole("combobox"));
    await waitFor(() => expect(optionTypes()).toEqual(grouped));
    expect(headings()).toEqual(["Data Sources", "Processing", "Utilities"]);
  });

  it("should_say_no_tools_match_when_neither_name_nor_description_matches", async () => {
    await openAndSearch("zzzqqq");
    expect(
      await screen.findByText("No tools match “zzzqqq”"),
    ).toBeInTheDocument();
    expect(screen.queryAllByRole("option")).toHaveLength(0);
  });
});
