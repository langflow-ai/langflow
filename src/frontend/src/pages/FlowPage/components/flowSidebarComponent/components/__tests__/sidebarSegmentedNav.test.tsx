import { fireEvent, render, screen } from "@testing-library/react";
import type { SidebarSection } from "@/components/ui/sidebar";
import enTranslations from "@/locales/en.json";
import SidebarSegmentedNav, { NAV_ITEMS } from "../sidebarSegmentedNav";

const mockNavigate = jest.fn();

// Mock the hooks and components
const mockUseSidebar: {
  activeSection: SidebarSection;
  setActiveSection: jest.Mock;
  toggleSidebar: jest.Mock;
  open: boolean;
} = {
  activeSection: "components" as SidebarSection,
  setActiveSection: jest.fn(),
  toggleSidebar: jest.fn(),
  open: true,
};

const mockUseSearchContext = {
  focusSearch: jest.fn(),
  isSearchFocused: false,
  setSearch: jest.fn(),
};

const mockPlaygroundStore = {
  setIsOpen: jest.fn(),
  setIsFullscreen: jest.fn(),
};

jest.mock("@/components/ui/sidebar", () => ({
  useSidebar: () => mockUseSidebar,
  SidebarMenu: ({
    children,
    className,
  }: {
    children: React.ReactNode;
    className?: string;
  }) => (
    <div data-testid="sidebar-menu" className={className}>
      {children}
    </div>
  ),
  SidebarMenuButton: ({
    children,
    onClick,
    isActive,
    className,
    size,
    "data-testid": testId,
  }: {
    children: React.ReactNode;
    onClick?: (e: React.MouseEvent) => void;
    isActive?: boolean;
    className?: string;
    size?: string;
    "data-testid"?: string;
  }) => (
    <button
      type="button"
      onClick={onClick}
      data-testid={testId}
      data-active={isActive}
      data-size={size}
      className={className}
    >
      {children}
    </button>
  ),
  SidebarMenuItem: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="sidebar-menu-item">{children}</div>
  ),
}));

jest.mock("react-router-dom", () => ({
  useParams: () => ({ id: "flow_123" }),
}));

jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => mockNavigate,
}));

jest.mock("../../index", () => ({
  useSearchContext: () => mockUseSearchContext,
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name, className }: { name: string; className?: string }) => (
    <div data-testid={`icon-${name}`} className={className}>
      {name}
    </div>
  ),
}));

jest.mock("@/components/common/shadTooltipComponent", () => ({
  __esModule: true,
  default: ({
    children,
    content,
    side,
  }: {
    children: React.ReactNode;
    content: string;
    side?: string;
  }) => (
    <div data-testid="tooltip" data-content={content} data-side={side}>
      {children}
    </div>
  ),
}));

jest.mock("@/utils/utils", () => ({
  cn: (...args: (string | undefined | null | boolean)[]) =>
    args.filter(Boolean).join(" "),
}));

jest.mock("@/stores/playgroundStore", () => ({
  // biome-ignore lint/suspicious/noExplicitAny: legacy
  usePlaygroundStore: (selector: (state: typeof mockPlaygroundStore) => any) =>
    selector(mockPlaygroundStore),
}));

describe("SidebarSegmentedNav", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    // Reset to default values
    mockUseSidebar.activeSection = "components" as SidebarSection;
    mockUseSidebar.open = true;
    mockUseSearchContext.isSearchFocused = false;
    jest.useFakeTimers();
    jest.clearAllTimers();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("renders all navigation items", () => {
    render(<SidebarSegmentedNav />);

    // Check that all nav items are rendered
    NAV_ITEMS.forEach((item) => {
      expect(screen.getByTestId(`sidebar-nav-${item.id}`)).toBeInTheDocument();
      expect(screen.getByTestId(`icon-${item.icon}`)).toBeInTheDocument();
    });
  });

  it("renders correct structure", () => {
    render(<SidebarSegmentedNav />);

    expect(screen.getByTestId("sidebar-menu")).toBeInTheDocument();
    expect(screen.getAllByTestId("sidebar-menu-item")).toHaveLength(
      NAV_ITEMS.length,
    );
    expect(screen.getAllByTestId("tooltip")).toHaveLength(NAV_ITEMS.length);
  });

  it("displays correct tooltips for each item", () => {
    render(<SidebarSegmentedNav />);

    NAV_ITEMS.forEach((item) => {
      const tooltips = screen.getAllByTestId("tooltip");
      // Mirror the t(key) mock: return translation if it exists, otherwise fall back to the key itself
      const expectedContent =
        (enTranslations[item.tooltip as keyof typeof enTranslations] as
          | string
          | undefined) ?? item.tooltip;
      const itemTooltip = tooltips.find(
        (tooltip) => tooltip.getAttribute("data-content") === expectedContent,
      );
      expect(itemTooltip).toBeInTheDocument();
      expect(itemTooltip).toHaveAttribute("data-side", "right");
    });
  });

  it("sets active state for current active section", () => {
    mockUseSidebar.activeSection = "mcp";
    render(<SidebarSegmentedNav />);

    const mcpButton = screen.getByTestId("sidebar-nav-mcp");
    expect(mcpButton).toHaveAttribute("data-active", "true");

    // Other buttons should not be active
    const componentsButton = screen.getByTestId("sidebar-nav-components");
    expect(componentsButton).toHaveAttribute("data-active", "false");
  });

  it("sets active state for bundles when activeSection is bundles", () => {
    mockUseSidebar.activeSection = "bundles";
    render(<SidebarSegmentedNav />);

    const bundlesButton = screen.getByTestId("sidebar-nav-bundles");
    expect(bundlesButton).toHaveAttribute("data-active", "true");
  });

  it("calls setActiveSection when clicking on different section", () => {
    render(<SidebarSegmentedNav />);

    const mcpButton = screen.getByTestId("sidebar-nav-mcp");
    fireEvent.click(mcpButton);

    expect(mockUseSidebar.setActiveSection).toHaveBeenCalledWith("mcp");
    expect(mockUseSidebar.setActiveSection).toHaveBeenCalledTimes(1);
  });

  it("resets search when changing active sections", () => {
    render(<SidebarSegmentedNav />);

    const mcpButton = screen.getByTestId("sidebar-nav-mcp");
    fireEvent.click(mcpButton);

    expect(mockUseSearchContext.setSearch).toHaveBeenCalledWith("");
    expect(mockUseSearchContext.setSearch).toHaveBeenCalledTimes(1);
  });

  it("toggles sidebar when clicking on currently active section", () => {
    mockUseSidebar.activeSection = "components";
    render(<SidebarSegmentedNav />);

    const componentsButton = screen.getByTestId("sidebar-nav-components");
    fireEvent.click(componentsButton);

    expect(mockUseSidebar.toggleSidebar).toHaveBeenCalledTimes(1);
    expect(mockUseSidebar.setActiveSection).not.toHaveBeenCalled();
  });

  it("resets search when toggling sidebar on active section", () => {
    mockUseSidebar.activeSection = "components";
    render(<SidebarSegmentedNav />);

    const componentsButton = screen.getByTestId("sidebar-nav-components");
    fireEvent.click(componentsButton);

    expect(mockUseSearchContext.setSearch).toHaveBeenCalledWith("");
    expect(mockUseSearchContext.setSearch).toHaveBeenCalledTimes(1);
  });

  it("opens sidebar and sets active section when sidebar is closed", () => {
    mockUseSidebar.open = false;
    render(<SidebarSegmentedNav />);

    const bundlesButton = screen.getByTestId("sidebar-nav-bundles");
    fireEvent.click(bundlesButton);

    expect(mockUseSidebar.setActiveSection).toHaveBeenCalledWith("bundles");
    expect(mockUseSidebar.toggleSidebar).toHaveBeenCalledTimes(1);
  });

  it("resets search when opening sidebar and changing sections", () => {
    mockUseSidebar.open = false;
    render(<SidebarSegmentedNav />);

    const bundlesButton = screen.getByTestId("sidebar-nav-bundles");
    fireEvent.click(bundlesButton);

    expect(mockUseSearchContext.setSearch).toHaveBeenCalledWith("");
    expect(mockUseSearchContext.setSearch).toHaveBeenCalledTimes(1);
  });

  it("renders accessibility labels correctly", () => {
    render(<SidebarSegmentedNav />);

    NAV_ITEMS.forEach((item) => {
      const button = screen.getByTestId(`sidebar-nav-${item.id}`);
      // Check for screen reader only text
      const srOnlySpan = button.querySelector(".sr-only");
      const expectedLabel =
        (enTranslations[item.label as keyof typeof enTranslations] as
          | string
          | undefined) ?? item.label;
      expect(srOnlySpan).toHaveTextContent(expectedLabel);
    });
  });

  it("applies correct CSS classes", () => {
    mockUseSidebar.activeSection = "mcp";
    render(<SidebarSegmentedNav />);

    const mcpButton = screen.getByTestId("sidebar-nav-mcp");
    expect(mcpButton).toHaveClass(
      "flex",
      "h-8",
      "w-8",
      "items-center",
      "justify-center",
      "rounded-md",
      "p-0",
      "transition-all",
      "duration-200",
      "bg-accent",
      "text-accent-foreground",
    );

    const componentsButton = screen.getByTestId("sidebar-nav-components");
    expect(componentsButton).toHaveClass(
      "flex",
      "h-8",
      "w-8",
      "items-center",
      "justify-center",
      "rounded-md",
      "p-0",
      "transition-all",
      "duration-200",
      "text-muted-foreground",
      "hover:bg-accent",
      "hover:text-accent-foreground",
    );
  });

  it("renders icons with correct styling", () => {
    render(<SidebarSegmentedNav />);

    NAV_ITEMS.forEach((item) => {
      const icon = screen.getByTestId(`icon-${item.icon}`);
      expect(icon).toHaveClass("h-5", "w-5");
    });
  });

  it("renders container with correct styling", () => {
    const { container } = render(<SidebarSegmentedNav />);

    const wrapper = container.firstChild as HTMLElement;
    expect(wrapper).toHaveClass(
      "flex",
      "h-full",
      "flex-col",
      "border-r",
      "border-border",
      "bg-background",
    );
  });

  it("renders SidebarMenu with correct styling", () => {
    render(<SidebarSegmentedNav />);

    const sidebarMenu = screen.getByTestId("sidebar-menu");
    expect(sidebarMenu).toHaveClass("gap-2", "py-1");
  });

  it("handles multiple rapid clicks correctly", () => {
    render(<SidebarSegmentedNav />);

    const mcpButton = screen.getByTestId("sidebar-nav-mcp");

    // Click multiple times rapidly
    fireEvent.click(mcpButton);
    fireEvent.click(mcpButton);
    fireEvent.click(mcpButton);

    // Should have called setActiveSection for each click since activeSection !== mcp
    expect(mockUseSidebar.setActiveSection).toHaveBeenCalledTimes(3);
    expect(mockUseSidebar.setActiveSection).toHaveBeenCalledWith("mcp");
  });

  it("renders a separator element before the memories nav item", () => {
    const { container } = render(<SidebarSegmentedNav />);
    // The separator is a plain <li aria-hidden="true"> injected before memories.
    // It must NOT carry role="separator" — that's an invalid ARIA role on <li>
    // (IBM Equal Access aria_role_valid) and is unnecessary since the element
    // is already fully hidden from the accessibility tree via aria-hidden.
    const separator = container.querySelector("li[aria-hidden='true']");
    expect(separator).toBeInTheDocument();
    expect(separator).not.toHaveAttribute("role");
  });

  it("separator renders only once", () => {
    const { container } = render(<SidebarSegmentedNav />);
    const separators = container.querySelectorAll("li[aria-hidden='true']");
    expect(separators).toHaveLength(1);
  });

  it("separator appears immediately before the first feature tab in the DOM order", () => {
    const { container } = render(<SidebarSegmentedNav />);
    const menuItems = container.querySelectorAll(
      "[data-testid='sidebar-menu-item'], li[aria-hidden='true']",
    );
    const nodes = Array.from(menuItems);
    const separatorIndex = nodes.findIndex(
      (n) => n.tagName === "LI" && !n.hasAttribute("data-testid"),
    );
    const agentButton = container.querySelector(
      '[data-testid="sidebar-nav-agent"]',
    );
    const agentItem = agentButton?.closest('[data-testid="sidebar-menu-item"]');
    const agentIndex = nodes.indexOf(agentItem as Element);
    // Agent is the first feature tab, so the separator sits immediately before it
    expect(separatorIndex).toBe(agentIndex - 1);
  });

  it("sidebar-menu has no direct div children between it and menu items", () => {
    const { container } = render(<SidebarSegmentedNav />);
    const sidebarMenu = container.querySelector('[data-testid="sidebar-menu"]');
    const directDivChildren = Array.from(sidebarMenu?.children ?? []).filter(
      (child) => child.tagName === "DIV" && !child.hasAttribute("data-testid"),
    );
    // No anonymous wrapper divs — each direct child is either a menu-item or separator
    expect(directDivChildren).toHaveLength(0);
  });

  it("exports NAV_ITEMS correctly", () => {
    expect(NAV_ITEMS).toHaveLength(8);
    expect(NAV_ITEMS[0]).toEqual({
      id: "components",
      icon: "component",
      label: "sidebar.nav.components",
      tooltip: "sidebar.nav.components",
    });
    expect(NAV_ITEMS[1]).toEqual({
      id: "mcp",
      icon: "Mcp",
      label: "sidebar.nav.mcp",
      tooltip: "sidebar.nav.mcp",
    });
    expect(NAV_ITEMS[2]).toEqual({
      id: "bundles",
      icon: "blocks",
      label: "sidebar.nav.bundles",
      tooltip: "sidebar.nav.bundles",
    });
    expect(NAV_ITEMS[3]).toEqual({
      id: "versions",
      icon: "History",
      label: "sidebar.nav.versions",
      tooltip: "sidebar.nav.versionHistory",
    });
    expect(NAV_ITEMS[4]).toEqual({
      id: "agent",
      icon: "Bot",
      label: "sidebar.nav.agent",
      tooltip: "sidebar.nav.agent",
    });
    expect(NAV_ITEMS[5]).toEqual({
      id: "memories",
      icon: "BrainCog",
      label: "memory.sidebarTitle",
      tooltip: "memory.sidebarTitle",
    });
    expect(NAV_ITEMS[6]).toEqual({
      id: "events",
      icon: "Zap",
      label: "sidebar.nav.triggerEvents",
      tooltip: "sidebar.nav.triggerEvents",
    });
    expect(NAV_ITEMS[7]).toEqual({
      id: "traces",
      icon: "Activity",
      label: "sidebar.nav.traces",
      tooltip: "sidebar.nav.traces",
    });
  });

  it("always shows the agent tab", () => {
    render(<SidebarSegmentedNav />);

    // The tab renders for every flow; eligibility is handled inside the tab.
    expect(screen.getByTestId("sidebar-nav-agent")).toBeInTheDocument();
    expect(screen.getByTestId("sidebar-nav-components")).toBeInTheDocument();
    expect(screen.getByTestId("sidebar-nav-memories")).toBeInTheDocument();
  });

  it("sets active section to traces when clicking traces", () => {
    render(<SidebarSegmentedNav />);

    const tracesButton = screen.getByTestId("sidebar-nav-traces");
    fireEvent.click(tracesButton);

    expect(mockPlaygroundStore.setIsOpen).toHaveBeenCalledWith(false);
    expect(mockPlaygroundStore.setIsFullscreen).toHaveBeenCalledWith(false);
    expect(mockUseSidebar.setActiveSection).toHaveBeenCalledWith("traces");
    expect(mockUseSidebar.toggleSidebar).not.toHaveBeenCalled();
  });

  it("toggles back to components when clicking traces while already active and open", () => {
    mockUseSidebar.activeSection = "traces";
    mockUseSidebar.open = true;
    render(<SidebarSegmentedNav />);

    const tracesButton = screen.getByTestId("sidebar-nav-traces");
    fireEvent.click(tracesButton);

    expect(mockPlaygroundStore.setIsOpen).toHaveBeenCalledWith(false);
    expect(mockPlaygroundStore.setIsFullscreen).toHaveBeenCalledWith(false);
    expect(mockUseSidebar.setActiveSection).toHaveBeenCalledWith("components");
    expect(mockUseSidebar.toggleSidebar).not.toHaveBeenCalled();
  });
});
