import { act, fireEvent, render, screen } from "@testing-library/react";
import HomePage from "..";

// The list used to decide "open" vs "select" from a Shift/Cmd state kept from
// keydown/keyup. A keyup it never saw (released inside the search box, or
// taken by a macOS shortcut such as Cmd+Shift+5) left it selecting on every
// plain click.

const PROJECT_ID = "project-1";
const FLOW_IDS = ["flow-a", "flow-b", "flow-c", "flow-d"];

const mockNavigate = jest.fn();
const mockFlows = FLOW_IDS.map((id) => ({
  id,
  name: id,
  description: "",
  folder_id: "project-1",
  is_component: false,
  updated_at: "2026-12-11T10:00:00Z",
  data: { nodes: [], edges: [] },
}));
const mockFolder = {
  id: "project-1",
  name: "Starter Project",
  description: "",
  parent_id: "",
  flows: [],
  components: [],
};
const mockFolderQueryResult = {
  data: {
    folder: mockFolder,
    flows: {
      items: mockFlows,
      page: 1,
      size: 12,
      total: mockFlows.length,
      pages: 1,
    },
  },
  isLoading: false,
};

jest.mock("react-router-dom", () => ({
  useLocation: () => ({ state: undefined }),
  useParams: () => ({ folderId: "project-1" }),
}));
jest.mock("@/components/common/paginatorComponent", () => () => null);
jest.mock("@/components/core/cardsWrapComponent", () => ({ children }) => (
  <>{children}</>
));
jest.mock(
  "@/components/core/flowBuilderWelcome/hooks/use-start-new-flow",
  () => ({ useStartNewFlow: () => jest.fn() }),
);
jest.mock("@/constants/constants", () => ({
  ...jest.requireActual("@/constants/constants"),
  IS_MAC: false,
}));
jest.mock("@/contexts/permissionsContext", () => ({
  PermissionsProvider: ({ children }) => <>{children}</>,
  usePermissions: () => ({ can: () => true }),
}));
jest.mock("@/controllers/API/queries/folders/use-get-folder", () => ({
  useGetFolderQuery: () => mockFolderQueryResult,
}));
jest.mock("@/customization/components/custom-banner", () => ({
  CustomBanner: () => null,
}));
jest.mock("@/customization/components/custom-McpServerTab", () => ({
  CustomMcpServerTab: () => null,
}));
jest.mock("@/customization/feature-flags", () => ({
  ENABLE_DATASTAX_LANGFLOW: false,
  ENABLE_MCP: true,
}));
jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => mockNavigate,
}));
jest.mock("@/hooks/flows/use-delete-flow", () => ({
  __esModule: true,
  default: () => ({ deleteFlow: jest.fn() }),
}));
jest.mock("@/modals/deleteConfirmationModal", () => () => null);
jest.mock("@/modals/exportModal", () => () => null);
jest.mock("@/modals/flowSettingsModal", () => () => null);
jest.mock("@/pages/MainPage/components/dropdown", () => () => null);
jest.mock("@/pages/MainPage/components/header", () => () => (
  <input data-testid="search-store-input" />
));
jest.mock("@/pages/MainPage/components/listSkeleton", () => () => null);
jest.mock("@/pages/MainPage/components/modalsComponent", () => () => null);
jest.mock("@/pages/MainPage/hooks/use-on-file-drop", () => ({
  __esModule: true,
  default: () => jest.fn(),
}));
jest.mock(
  "@/pages/MainPage/pages/deploymentsPage/deployments-page",
  () => () => null,
);
jest.mock("@/pages/MainPage/pages/emptyFolder", () => () => null);
jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (selector) => selector({ flows: mockFlows }),
}));
jest.mock("@/stores/foldersStore", () => ({
  useFolderStore: (selector) =>
    selector({ myCollectionId: "project-1", folders: [mockFolder] }),
}));

const renderHome = async () => {
  render(<HomePage type="flows" />);
  await act(async () => {});
};

const openButton = (flowId: string) =>
  screen
    .getAllByTestId("list-card-open-button")
    .find((button) =>
      button.getAttribute("aria-labelledby")?.endsWith(`flow-name-${flowId}`),
    )!;

const checkbox = (flowId: string) => screen.getByTestId(`checkbox-${flowId}`);

const checkedFlows = () =>
  FLOW_IDS.filter((id) => checkbox(id).getAttribute("aria-checked") === "true");

const flowLink = (flowId: string) => `/flow/${flowId}/folder/${PROJECT_ID}`;

// Shift goes down outside the search box, then Shift+Tab moves the focus back
// into it, so the keyup lands in the text field.
const releaseShiftInsideSearchBox = () => {
  fireEvent.keyDown(document.body, { key: "Shift" });
  fireEvent.keyUp(screen.getByTestId("search-store-input"), { key: "Shift" });
};

// A macOS shortcut such as Cmd+Shift+5 takes the keyup away from the page.
const pressShiftWithoutKeyUp = () => {
  fireEvent.keyDown(document.body, { key: "Shift" });
};

describe("HomePage flow list click modifiers", () => {
  beforeEach(() => {
    mockNavigate.mockClear();
  });

  it("should_open_the_flow_when_plain_click_follows_a_shift_keyup_in_the_search_box", async () => {
    await renderHome();
    releaseShiftInsideSearchBox();

    fireEvent.click(openButton("flow-a"));

    expect(mockNavigate).toHaveBeenCalledWith(flowLink("flow-a"));
    expect(checkedFlows()).toEqual([]);
  });

  it("should_open_each_flow_when_plain_clicks_follow_a_shift_with_no_keyup", async () => {
    await renderHome();
    pressShiftWithoutKeyUp();

    fireEvent.click(openButton("flow-a"));
    fireEvent.click(openButton("flow-c"));

    expect(mockNavigate).toHaveBeenNthCalledWith(1, flowLink("flow-a"));
    expect(mockNavigate).toHaveBeenNthCalledWith(2, flowLink("flow-c"));
    expect(checkedFlows()).toEqual([]);
  });

  it("should_select_only_the_clicked_checkboxes_when_shift_has_no_keyup", async () => {
    await renderHome();
    pressShiftWithoutKeyUp();

    fireEvent.click(checkbox("flow-a"));
    fireEvent.click(checkbox("flow-c"));

    expect(checkedFlows()).toEqual(["flow-a", "flow-c"]);
  });

  it("should_select_the_range_when_shift_is_held_during_the_clicks", async () => {
    await renderHome();

    fireEvent.keyDown(document.body, { key: "Shift", shiftKey: true });
    fireEvent.click(openButton("flow-a"), { shiftKey: true });
    fireEvent.click(openButton("flow-c"), { shiftKey: true });
    fireEvent.keyUp(document.body, { key: "Shift" });

    expect(checkedFlows()).toEqual(["flow-a", "flow-b", "flow-c"]);
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it("should_select_the_range_when_shift_is_held_on_a_checkbox", async () => {
    await renderHome();

    fireEvent.click(checkbox("flow-a"));
    fireEvent.keyDown(document.body, { key: "Shift", shiftKey: true });
    fireEvent.click(checkbox("flow-d"), { shiftKey: true });
    fireEvent.keyUp(document.body, { key: "Shift" });

    expect(checkedFlows()).toEqual(FLOW_IDS);
  });

  it("should_toggle_single_flows_when_ctrl_is_held_during_the_clicks", async () => {
    await renderHome();

    fireEvent.keyDown(document.body, { key: "Control", ctrlKey: true });
    fireEvent.click(openButton("flow-a"), { ctrlKey: true });
    fireEvent.click(openButton("flow-c"), { ctrlKey: true });
    fireEvent.keyUp(document.body, { key: "Control" });

    expect(checkedFlows()).toEqual(["flow-a", "flow-c"]);
    expect(mockNavigate).not.toHaveBeenCalled();
  });
});
