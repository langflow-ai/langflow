import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { SidebarProvider } from "@/components/ui/sidebar";
import ToolsTable from "@/modals/toolsModal/components/toolsTable";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useTypesStore } from "@/stores/typesStore";
import { ToolRowDetail } from "../components/tool-row-detail";
import { parseCatalogRows } from "../helpers/parsing";
import type { ActionCopyNote } from "../tool-catalog.types";
import { component, inputField } from "./fixtures";

jest.mock("nanoid", () => ({ nanoid: () => "test-id" }));
// The one network edge of the real Settings form: the user's global variables.
jest.mock("@/controllers/API/queries/variables", () => ({
  ...jest.requireActual("@/controllers/API/queries/variables"),
  useGetGlobalVariables: () => ({
    data: [
      { id: "v1", name: "ASTRA_DB_APPLICATION_TOKEN", type: "Credential" },
    ],
    isFetchedAfterMount: true,
    isFetching: false,
    fetchStatus: "idle",
    isSuccess: true,
  }),
}));

// Real ToolsTable (ag-grid) and real ParameterRenderComponent. An imported row whose action has no
// display_name used to crash the whole page when the dialog opened.
const importedRow = parseCatalogRows([
  {
    id: "row-1",
    component_type: "URLComponent",
    display_name: "URL",
    status: true,
    actions: [{ name: "fetch_content", tags: ["fetch_content"], status: true }],
  },
])[0];

const tokenField = inputField({
  display_name: "Astra DB Application Token",
  _input_type: "SecretStrInput",
  password: true,
  required: true,
  load_from_db: true,
  value: "ASTRA_DB_APPLICATION_TOKEN",
});

beforeEach(() => {
  useFlowsManagerStore.setState({ currentFlowId: "flow-1" });
  useTypesStore.setState({
    templates: {
      URLComponent: component("URL", {
        urls: inputField({ tool_mode: true }),
        token: tokenField,
      }),
    },
  });
});

const detailProps = () => ({
  row: importedRow,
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

// A wired node's tools_metadata reaches the table without parseActions.
function RawTable({
  rows,
  open,
  onSave,
}: {
  rows: Record<string, unknown>[];
  open: boolean;
  onSave: (value: unknown) => void;
}) {
  const [data, setData] = useState<Record<string, unknown>[]>([]);
  return (
    <SidebarProvider defaultOpen={false}>
      <ToolsTable
        rows={rows}
        data={data}
        setData={setData}
        isAction={false}
        placeholder=""
        open={open}
        handleOnNewValue={(changes) => onSave(changes.value)}
      />
    </SidebarProvider>
  );
}

describe("ToolRowDetail with the real Actions table", () => {
  it("should_open_and_show_the_action_name_when_the_action_has_no_display_name", async () => {
    const p = detailProps();
    render(<ToolRowDetail {...p} />);
    expect(await screen.findByText("Fetch Content")).toBeInTheDocument();

    await userEvent.setup().keyboard("{Escape}");
    await waitFor(() => expect(p.onClose).toHaveBeenCalled());
    expect(p.onCommitActions).toHaveBeenCalledWith([
      expect.objectContaining({ name: "fetch_content", status: true }),
    ]);
  });
});

describe("ToolRowDetail with the real Settings form", () => {
  it("should_show_an_untouched_token_as_its_default_global_variable_without_saving_it", async () => {
    const user = userEvent.setup();
    const p = detailProps();
    render(<ToolRowDetail {...p} />);

    await user.click(screen.getByRole("tab", { name: "Settings" }));

    expect(
      screen.getByRole("button", { name: "Remove ASTRA_DB_APPLICATION_TOKEN" }),
    ).toBeInTheDocument();
    expect(p.onUpdateRow).not.toHaveBeenCalled();
  });
});

describe("ToolsTable with raw rows", () => {
  it.each([undefined, "", null])(
    "should_show_the_name_and_save_on_close_when_display_name_is_%p",
    async (displayName) => {
      const rows = [
        {
          name: "fetch_content",
          display_name: displayName,
          description: "",
          tags: ["fetch_content"],
          status: true,
        },
      ];
      const onSave = jest.fn();
      const { rerender } = render(
        <RawTable rows={rows} open onSave={onSave} />,
      );
      expect(await screen.findByText("Fetch Content")).toBeInTheDocument();

      rerender(<RawTable rows={rows} open={false} onSave={onSave} />);
      expect(onSave).toHaveBeenCalledWith([
        expect.objectContaining({ name: "fetch_content", status: true }),
      ]);
    },
  );
});
