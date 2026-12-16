import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { useTypesStore } from "@/stores/typesStore";
import { ToolRowDetail } from "../components/tool-row-detail";
import type { ActionCopyNote, ToolActionRow } from "../tool-catalog.types";
import { action, component, inputField, row } from "./fixtures";

// Stands in for the ag-grid table with its real contract: it edits a draft
// and saves the draft through handleOnNewValue when `open` turns false.
jest.mock("@/modals/toolsModal/components/toolsTable", () => ({
  __esModule: true,
  default: function ToolsTableStub({
    data,
    setData,
    open,
    handleOnNewValue,
  }: {
    data: ToolActionRow[];
    setData: (rows: ToolActionRow[]) => void;
    open: boolean;
    handleOnNewValue: (changes: { value: ToolActionRow[] }) => void;
  }) {
    useEffect(() => {
      if (!open) handleOnNewValue({ value: data });
    }, [open]);
    return (
      <button
        type="button"
        onClick={() =>
          setData(data.map((a, i) => (i === 0 ? { ...a, status: false } : a)))
        }
      >
        untick first action
      </button>
    );
  },
}));
jest.mock("@/components/core/parameterRenderComponent", () => ({
  ParameterRenderComponent: ({
    name,
    templateValue,
    ariaLabelledBy,
    handleOnNewValue,
  }: {
    name: string;
    templateValue: unknown;
    ariaLabelledBy: string;
    handleOnNewValue: (changes: { value: unknown }) => void;
  }) => (
    <input
      data-testid={`setting-${name}`}
      aria-labelledby={ariaLabelledBy}
      defaultValue={String(templateValue ?? "")}
      onBlur={(event) => handleOnNewValue({ value: event.target.value })}
    />
  ),
}));

const longInfo = `First line\nSecond line ${"y".repeat(200)}`;
const urlComponent = component("URL", {
  urls: inputField({ tool_mode: true, display_name: "URLs" }),
  format: inputField({ display_name: "Format", info: longInfo }),
  api_key: inputField({ display_name: "API Key", required: true }),
  timeout: inputField({ display_name: "Timeout", advanced: true }),
});

const props = () => ({
  row: row({ label: "Docs URL" }),
  fieldIdPrefix: "agent::tool_catalog-row-1",
  isUnavailable: false,
  isWired: false,
  disabled: false,
  notes: [] as ActionCopyNote[],
  onClose: jest.fn(),
  onCommitActions: jest.fn(),
  onUpdateRow: jest.fn(),
  onTurnOff: jest.fn(),
  onDismissNote: jest.fn(),
});

beforeEach(() => {
  useTypesStore.setState({ templates: { URLComponent: urlComponent } });
});

describe("ToolRowDetail", () => {
  it("should_save_unticked_actions_and_close_when_the_dialog_closes", async () => {
    const user = userEvent.setup();
    const p = props();
    render(<ToolRowDetail {...p} />);

    await user.click(
      screen.getByRole("button", { name: "untick first action" }),
    );
    expect(p.onCommitActions).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");

    await waitFor(() => expect(p.onClose).toHaveBeenCalled());
    expect(p.onCommitActions).toHaveBeenCalledWith([
      action("fetch_content", false),
      action("fetch_text"),
    ]);
  });

  it("should_save_the_actions_when_switching_to_settings", async () => {
    const user = userEvent.setup();
    const p = props();
    render(<ToolRowDetail {...p} />);

    await user.click(screen.getByRole("tab", { name: "Settings" }));

    expect(p.onCommitActions).toHaveBeenCalledTimes(1);
    expect(p.onClose).not.toHaveBeenCalled();
  });

  it("should_rename_the_copy_and_fall_back_to_the_component_name_when_cleared", async () => {
    const user = userEvent.setup();
    const p = props();
    render(<ToolRowDetail {...p} />);
    const input = screen.getByLabelText("Label");

    await user.clear(input);
    await user.type(input, "Release notes{Enter}");
    expect(p.onUpdateRow).toHaveBeenLastCalledWith("row-1", {
      label: "Release notes",
    });

    await user.clear(input);
    await user.tab();
    expect(p.onUpdateRow).toHaveBeenLastCalledWith("row-1", { label: "URL" });
    expect(input).toHaveValue("URL");
  });

  it("should_keep_a_long_label_clear_of_the_close_button", () => {
    const longLabel = "x".repeat(320);
    render(<ToolRowDetail {...props()} row={row({ label: longLabel })} />);

    const title = screen.getByTitle(longLabel);
    expect(title).toHaveClass("truncate");
    const header = screen.getByRole("dialog").querySelector(".pr-12");
    expect(header).toContainElement(title);
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
  });

  it("should_label_the_tool_search_switch_and_save_each_toggle", async () => {
    const user = userEvent.setup();
    const p = props();
    const { rerender } = render(<ToolRowDetail {...p} />);

    const toggle = screen.getByRole("switch", { name: "Use with tool search" });
    expect(toggle).toHaveAccessibleDescription(
      "When the Agent has more tools than its tool search threshold, this tool loads only after the model searches for it. Turn off to always load it.",
    );
    expect(toggle).toBeChecked();

    await user.click(toggle);
    expect(p.onUpdateRow).toHaveBeenLastCalledWith("row-1", {
      searchable: false,
    });

    rerender(<ToolRowDetail {...p} row={row({ searchable: false })} />);
    expect(toggle).not.toBeChecked();
    toggle.focus();
    await user.keyboard(" ");
    expect(p.onUpdateRow).toHaveBeenLastCalledWith("row-1", {
      searchable: true,
    });
  });

  it("should_lock_the_tool_search_switch_when_the_node_is_locked", () => {
    render(<ToolRowDetail {...props()} disabled />);
    expect(
      screen.getByRole("switch", { name: "Use with tool search" }),
    ).toBeDisabled();
  });

  it("should_prompt_for_a_different_label_when_also_wired", () => {
    render(<ToolRowDetail {...props()} isWired />);
    expect(
      screen.getByText(
        "Already wired into this Agent. Give this copy a different label so you can tell them apart.",
      ),
    ).toBeInTheDocument();
  });

  it("should_show_required_and_basic_settings_first_and_fold_advanced_ones", async () => {
    const user = userEvent.setup();
    const p = props();
    render(<ToolRowDetail {...p} />);
    await user.click(screen.getByRole("tab", { name: "Settings" }));

    const apiKey = screen.getByTestId("setting-api_key");
    const format = screen.getByTestId("setting-format");
    expect(
      apiKey.compareDocumentPosition(format) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(screen.queryByTestId("setting-urls")).not.toBeInTheDocument();
    const advanced = screen
      .getByText("Advanced settings (1)")
      .closest("details");
    expect(advanced).not.toHaveAttribute("open");
    expect(advanced).toContainElement(screen.getByTestId("setting-timeout"));
    expect(screen.getByTestId("setting-format")).toHaveAccessibleName("Format");

    const info = screen.getByText(/First line/);
    expect(info).toHaveClass("whitespace-pre-line", "[overflow-wrap:anywhere]");
    expect(info.textContent).toBe(longInfo);

    await user.type(format, "HTML");
    await user.tab();
    expect(p.onUpdateRow).toHaveBeenCalledWith("row-1", expect.any(Function));
    expect(
      p.onUpdateRow.mock.calls.at(-1)[1](row({ settings: { timeout: 3 } })),
    ).toEqual({
      settings: { timeout: 3, format: "HTML" },
      settings_load_from_db: [],
    });
  });

  it("should_explain_an_unavailable_tool_instead_of_a_settings_form", async () => {
    const user = userEvent.setup();
    useTypesStore.setState({ templates: { Other: urlComponent } });
    render(
      <ToolRowDetail
        {...props()}
        row={row({ component_type: "NoSuchComponent" })}
        isUnavailable
      />,
    );
    const hint = "Not available here: not installed or blocked by your admin.";
    expect(screen.getByText(hint)).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Settings" }));
    expect(screen.getAllByText(hint)).toHaveLength(2);
  });

  it("should_say_when_a_tool_has_no_settings", async () => {
    const user = userEvent.setup();
    useTypesStore.setState({
      templates: {
        URLComponent: component("URL", {
          urls: inputField({ tool_mode: true }),
        }),
      },
    });
    render(<ToolRowDetail {...props()} />);
    await user.click(screen.getByRole("tab", { name: "Settings" }));
    expect(screen.getByText("This tool has no settings.")).toBeInTheDocument();
  });

  it("should_name_the_other_copy_and_turn_the_action_off_there", async () => {
    const user = userEvent.setup();
    const p = props();
    const note: ActionCopyNote = {
      sourceId: "row-1",
      tag: "fetch_content",
      actionName: "fetch_content",
      copy: {
        kind: "catalog",
        id: "row-2",
        label: "News URL",
        componentType: "URLComponent",
        actions: [action("fetch_content")],
      },
    };
    render(<ToolRowDetail {...p} notes={[note]} />);

    expect(
      screen.getByText("fetch_content is still on in News URL."),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Turn off in News URL" }),
    );
    expect(p.onTurnOff).toHaveBeenCalledWith(note);
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(p.onDismissNote).toHaveBeenCalledWith(note);
  });
});
