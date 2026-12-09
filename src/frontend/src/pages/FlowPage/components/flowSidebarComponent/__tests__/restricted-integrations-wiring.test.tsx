import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import type { RestrictedIntegrationProviderRead } from "@/controllers/API/queries/connections/types";
import {
  SearchContext,
  type SearchContextType,
} from "../context/SearchContext";
import { RESTRICTED_INTEGRATIONS_GROUP } from "../helpers/constants";
import { FlowSidebarComponent } from "../index";

// The sidebar shell and every section are stubbed: these tests are about what
// FlowSidebarComponent hands them, not how they render it.
type ShellProps = { children?: ReactNode };
const mockSidebarState = {
  activeSection: "search",
  setOpen: jest.fn(),
  setActiveSection: jest.fn(),
  open: true,
};
jest.mock("@/components/ui/sidebar", () => ({
  Sidebar: ({ children }: ShellProps) => <div>{children}</div>,
  SidebarContent: ({ children }: ShellProps) => <div>{children}</div>,
  SidebarFooter: ({ children }: ShellProps) => <div>{children}</div>,
  useSidebar: () => mockSidebarState,
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("@/components/common/shadTooltipComponent", () => ({
  __esModule: true,
  default: ({ children }: ShellProps) => <>{children}</>,
}));

jest.mock("@/utils/styleUtils", () => ({
  nodeColors: {},
  SIDEBAR_BUNDLES: [{ display_name: "Slack", name: "slack", icon: "Slack" }],
  SIDEBAR_CATEGORIES: [
    { display_name: "Input / Output", name: "input_output", icon: "Cable" },
  ],
}));

let mockPaletteData: Record<string, Record<string, unknown>> = {};
jest.mock("@/stores/typesStore", () => ({
  useTypesStore: (selector: (state: { data: unknown }) => unknown) =>
    selector({ data: mockPaletteData }),
}));

const mockFlowState = {
  getFilterEdge: [] as unknown[],
  setFilterEdge: jest.fn(),
  filterType: undefined as unknown,
  getFilterComponent: "",
  setFilterComponent: jest.fn(),
  currentFlow: undefined,
};
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) => selector(mockFlowState),
}));

jest.mock("@/stores/utilityStore", () => ({
  useUtilityStore: (selector: (state: unknown) => unknown) =>
    selector({ catalogGovernanceEnabled: false }),
}));

// Hook results are module constants: a fresh array or function on every
// render would read as new data and re-run the sidebar's effects forever.
const mockMcpServers = { data: [], isLoading: false, isSuccess: true };
jest.mock("@/controllers/API/queries/mcp/use-get-mcp-servers", () => ({
  useGetMCPServers: () => mockMcpServers,
}));

const mockAddComponent = jest.fn();
jest.mock("@/hooks/use-add-component", () => ({
  useAddComponent: () => mockAddComponent,
}));

let mockRestricted: RestrictedIntegrationProviderRead[] = [];
const mockAvailable = new Map();
jest.mock("../hooks/useSidebarIntegrationAvailability", () => ({
  useSidebarIntegrationAvailability: () => ({
    available: mockAvailable,
    restricted: mockRestricted,
  }),
}));

const mockPanel = {
  isFullSidebarPanelMounted: true,
  isFullSidebarPanelShown: true,
};
jest.mock("../hooks/useSegmentedSidebarPanel", () => ({
  useSegmentedSidebarPanel: () => mockPanel,
}));

const mockVersionLink = {
  requestedVersionId: null,
  consumeVersionLink: jest.fn(),
};
jest.mock("../hooks/useVersionHistoryLink", () => ({
  useVersionHistoryLink: () => mockVersionLink,
}));

jest.mock("../hooks/useSidebarHotkeys", () => ({
  useSidebarHotkeys: () => true,
}));

jest.mock("../components/categoryGroup", () => ({
  CategoryGroup: () => <div data-testid="category-group" />,
}));

jest.mock("../components/emptySearchComponent", () => ({
  __esModule: true,
  default: () => <div data-testid="no-results" />,
}));

jest.mock("../components/FlowVersionSidebarContent", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../components/McpSidebarGroup", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../components/sidebarFooterButtons", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../components/sidebarHeader", () => ({
  SidebarHeaderComponent: () => null,
}));

jest.mock("../components/sidebarSegmentedNav", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../components/sidebarBundles", () => ({
  __esModule: true,
  default: ({
    restrictedProviders = [],
    openCategories,
  }: {
    restrictedProviders?: readonly RestrictedIntegrationProviderRead[];
    openCategories: string[];
  }) => (
    <div
      data-testid="bundles"
      data-restricted={restrictedProviders
        .map((provider) => provider.provider_id)
        .join(",")}
      data-open={openCategories.join(",")}
    />
  ),
}));

const JIRA: RestrictedIntegrationProviderRead = {
  provider_id: "jira",
  display_name: "Jira Cloud",
  icon: "Jira",
  reason: "organization_policy",
};

const chatInput = {
  display_name: "Chat Input",
  description: "Get chat inputs from the Playground.",
  template: {},
};

const slackSend = {
  display_name: "Slack: Send Message",
  description: "Post a message to a Slack channel.",
  template: {},
};

function renderSidebar(search = "") {
  const context: SearchContextType = {
    focusSearch: jest.fn(),
    isSearchFocused: false,
    search,
    setSearch: jest.fn(),
  };
  return render(
    <SearchContext.Provider value={context}>
      <FlowSidebarComponent />
    </SearchContext.Provider>,
  );
}

beforeEach(() => {
  mockPaletteData = { input_output: { ChatInput: chatInput } };
  mockRestricted = [JIRA];
  mockSidebarState.activeSection = "search";
  mockFlowState.getFilterEdge = [];
  mockFlowState.filterType = undefined;
  mockFlowState.getFilterComponent = "";
});

describe("FlowSidebarComponent with turned-off integrations", () => {
  it("shows the turned-off group, not 'No components found', for a search that matches only Jira", () => {
    renderSidebar("jira");

    expect(screen.queryByTestId("no-results")).not.toBeInTheDocument();
    const bundles = screen.getByTestId("bundles");
    expect(bundles).toHaveAttribute("data-restricted", "jira");
  });

  it("opens the turned-off group for that search", () => {
    renderSidebar("jira");

    expect(
      screen.getByTestId("bundles").getAttribute("data-open")?.split(","),
    ).toContain(RESTRICTED_INTEGRATIONS_GROUP);
  });

  it("keeps 'No components found' when the search matches nothing at all", () => {
    mockRestricted = [];

    renderSidebar("jira");

    expect(screen.getByTestId("no-results")).toBeInTheDocument();
    expect(screen.queryByTestId("bundles")).not.toBeInTheDocument();
  });

  it("lists every turned-off integration at the end of Bundles without a search", () => {
    mockSidebarState.activeSection = "bundles";
    mockPaletteData = { slack: { SlackSendMessage: slackSend } };

    renderSidebar();

    const bundles = screen.getByTestId("bundles");
    expect(bundles).toHaveAttribute("data-restricted", "jira");
    expect(bundles.getAttribute("data-open")).not.toContain(
      RESTRICTED_INTEGRATIONS_GROUP,
    );
  });

  it("shows Bundles for the group alone when no bundle has a component", () => {
    mockSidebarState.activeSection = "bundles";

    renderSidebar();

    expect(screen.getByTestId("bundles")).toHaveAttribute(
      "data-restricted",
      "jira",
    );
  });

  it("hides the group under a port filter", () => {
    mockFlowState.filterType = { type: "Message", source: "node-1" };
    mockPaletteData = { slack: { SlackSendMessage: slackSend } };

    renderSidebar();

    expect(screen.getByTestId("bundles")).toHaveAttribute(
      "data-restricted",
      "",
    );
  });

  it("does not let a port filter with no match fall back on the group", () => {
    mockFlowState.filterType = { type: "Message", source: "node-1" };
    mockPaletteData = {};

    renderSidebar();

    expect(screen.getByTestId("no-results")).toBeInTheDocument();
    expect(screen.queryByTestId("bundles")).not.toBeInTheDocument();
  });
});
