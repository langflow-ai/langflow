import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { axe } from "@/utils/a11y-test";
import { SidebarDraggableComponent } from "../sidebarDraggableComponent";

// Mock all external dependencies
jest.mock(
  "@/components/common/storeCardComponent/utils/convert-test-name",
  () => ({
    convertTestName: (name: string) => name.toLowerCase().replace(/\s+/g, "-"),
  }),
);

jest.mock("@/components/ui/badge", () => ({
  Badge: ({
    children,
    variant,
    size,
    className,
  }: {
    children: React.ReactNode;
    variant: string;
    size: string;
    className?: string;
  }) => (
    <span data-testid={`badge-${variant}-${size}`} className={className}>
      {children}
    </span>
  ),
}));

jest.mock("@/components/ui/button", () => ({
  Button: ({
    children,
    onClick,
    className,
    variant,
    size,
    tabIndex,
    ...props
  }: {
    children: React.ReactNode;
    onClick?: () => void;
    className?: string;
    variant?: string;
    size?: string;
    tabIndex?: number;
    [key: string]: unknown;
  }) => (
    <button
      onClick={onClick}
      className={className}
      tabIndex={tabIndex}
      data-variant={variant}
      data-size={size}
      {...props}
    >
      {children}
    </button>
  ),
}));

const mockDeleteFlow = jest.fn();
jest.mock("@/hooks/flows/use-delete-flow", () => ({
  __esModule: true,
  default: () => ({
    deleteFlow: mockDeleteFlow,
  }),
}));

const mockAddComponentFn = jest.fn();
jest.mock("@/hooks/use-add-component", () => ({
  useAddComponent: jest.fn(() => mockAddComponentFn),
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name, className }: { name: string; className?: string }) => (
    <span data-testid={`icon-${name}`} className={className}>
      {name}
    </span>
  ),
  ForwardedIconComponent: ({
    name,
    className,
  }: {
    name: string;
    className?: string;
  }) => (
    <span data-testid={`forwarded-icon-${name}`} className={className}>
      {name}
    </span>
  ),
}));

jest.mock("@/components/common/shadTooltipComponent", () => ({
  __esModule: true,
  default: ({
    children,
    content,
    styleClasses,
  }: {
    children: React.ReactNode;
    content?: string;
    styleClasses?: string;
  }) => (
    <div data-testid="tooltip" data-content={content} className={styleClasses}>
      {children}
    </div>
  ),
}));

// Store the onValueChange function so we can call it in tests
let mockOnValueChange: ((value: string) => void) | undefined;

jest.mock("@/components/ui/select", () => ({
  Select: ({
    children,
    onValueChange,
    onOpenChange,
    open,
    ...props
  }: {
    children: React.ReactNode;
    onValueChange?: (value: string) => void;
    onOpenChange?: (open: boolean) => void;
    open?: boolean;
    [key: string]: unknown;
  }) => {
    // Store the onValueChange function so we can use it in tests
    mockOnValueChange = onValueChange;
    return (
      <div
        data-testid="select"
        data-open={open}
        data-on-value-change={onValueChange?.toString()}
        data-on-open-change={onOpenChange?.toString()}
        {...props}
      >
        {children}
      </div>
    );
  },
  SelectContent: ({
    children,
    position,
    side,
    sideOffset,
    style,
  }: {
    children: React.ReactNode;
    position?: string;
    side?: string;
    sideOffset?: number;
    style?: React.CSSProperties;
  }) => (
    <div
      data-testid="select-content"
      data-position={position}
      data-side={side}
      data-side-offset={sideOffset}
      style={style}
    >
      {children}
    </div>
  ),
  SelectItem: ({
    children,
    value,
    ...props
  }: {
    children: React.ReactNode;
    value: string;
    [key: string]: unknown;
  }) => (
    <button
      data-testid={props["data-testid"] || `select-item-${value}`}
      data-value={value}
      onClick={() => mockOnValueChange?.(value)}
      {...props}
    >
      {children}
    </button>
  ),
  SelectTrigger: ({
    children,
    tabIndex,
    ...props
  }: {
    children?: React.ReactNode;
    tabIndex?: number;
    [key: string]: unknown;
  }) => (
    <div
      data-testid="select-trigger"
      role="combobox"
      aria-expanded={false}
      tabIndex={tabIndex}
      {...props}
    >
      {children}
    </div>
  ),
}));

jest.mock("@/stores/darkStore", () => ({
  useDarkStore: () => ({
    version: "1.0.0",
  }),
}));

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (
    selector: (state: {
      flows: Array<{ id: string; name: string }>;
    }) => unknown,
  ) =>
    selector({
      flows: [
        { id: "flow1", name: "Test Flow" },
        { id: "flow2", name: "Another Flow" },
      ],
    }),
}));

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector: (state: { currentFlow: { id: string } }) => unknown) =>
    selector({ currentFlow: { id: "flow1" } }),
}));

let mockPermissionPending = false;
let mockPermissionDenied = false;
jest.mock("@/contexts/permissionsContext", () => ({
  useIsFlowPermissionPending: () => mockPermissionPending,
  // Read-only is true for both halves of the gate, mirroring the real hook.
  useIsFlowReadOnly: () => mockPermissionPending || mockPermissionDenied,
}));

jest.mock("@/utils/reactflowUtils", () => ({
  createFlowComponent: jest.fn(),
  downloadNode: jest.fn(),
  getNodeId: jest.fn().mockReturnValue("test-node-id"),
}));

jest.mock("@/utils/utils", () => ({
  cn: (...classes: (string | undefined | null | boolean)[]) =>
    classes.filter(Boolean).join(" "),
  removeCountFromString: (str: string) => str.replace(/\d+$/, ""),
}));

describe("SidebarDraggableComponent", () => {
  const mockOnDragStart = jest.fn();

  const mockAPIClass = {
    description: "Test component",
    template: {},
    display_name: "Test Component",
    documentation: "Test docs",
    icon: "TestIcon",
  };

  const defaultProps = {
    sectionName: "TestSection",
    display_name: "Test Component",
    icon: "TestIcon",
    itemName: "test-component",
    error: false,
    color: "#FF0000",
    onDragStart: mockOnDragStart,
    apiClass: mockAPIClass,
    official: true,
    beta: false,
    legacy: false,
    disabled: false,
  };

  beforeEach(() => {
    jest.clearAllMocks();
    mockOnValueChange = undefined;
    mockDeleteFlow.mockClear();
    mockPermissionPending = false;
    mockPermissionDenied = false;
  });

  describe("Accessibility", () => {
    it("should_have_no_axe_violations", async () => {
      const { container } = render(
        <SidebarDraggableComponent {...defaultProps} />,
      );

      expect(await axe(container)).toHaveNoViolations();
    });
  });

  describe("Basic Rendering", () => {
    it("should render component with correct structure", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getByTestId("select")).toBeInTheDocument();
      expect(screen.getAllByTestId("tooltip").length).toBeGreaterThan(0);
      expect(
        screen.getByTestId(/testsectiontest component/i),
      ).toBeInTheDocument();
      expect(screen.getByTestId("forwarded-icon-TestIcon")).toBeInTheDocument();
      expect(screen.getByText("Test Component")).toBeInTheDocument();
    });

    it("should display component name", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getByText("Test Component")).toBeInTheDocument();
    });

    it("should display component icon", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getByTestId("forwarded-icon-TestIcon")).toBeInTheDocument();
    });

    it("should have correct test id format", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.getByTestId("testsection_test component_draggable"),
      ).toBeInTheDocument();
    });

    it("should not show a grip icon, which neither drags nor opens anything", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.queryByTestId("forwarded-icon-GripVertical"),
      ).not.toBeInTheDocument();
    });

    it("should mark a trigger with a lightning icon before its name", () => {
      // The server stamps triggers in metadata, which APIClassType's index
      // signature does not admit.
      const trigger = {
        ...mockAPIClass,
        metadata: { trigger_kind: "slack.message" },
      } as unknown as typeof mockAPIClass;
      render(
        <SidebarDraggableComponent {...defaultProps} apiClass={trigger} />,
      );

      const lightning = screen.getByTestId("forwarded-icon-Zap");
      const name = screen.getByText("Test Component");
      expect(
        lightning.compareDocumentPosition(name) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    });

    it("should not mark an action with the lightning icon", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.queryByTestId("forwarded-icon-Zap"),
      ).not.toBeInTheDocument();
    });

    it("should render add component button when not disabled", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.getByTestId("add-component-button-test-component"),
      ).toBeInTheDocument();
      expect(screen.getByTestId("forwarded-icon-Plus")).toBeInTheDocument();
    });
  });

  describe("Badge Rendering", () => {
    it("should render Beta badge when beta prop is true", () => {
      const propsWithBeta = { ...defaultProps, beta: true };

      render(<SidebarDraggableComponent {...propsWithBeta} />);

      expect(screen.getByTestId("badge-purpleStatic-xq")).toBeInTheDocument();
      expect(screen.getByText("Beta")).toBeInTheDocument();
    });

    it("should render Legacy badge when legacy prop is true", () => {
      const propsWithLegacy = { ...defaultProps, legacy: true };

      render(<SidebarDraggableComponent {...propsWithLegacy} />);

      expect(
        screen.getByTestId("badge-secondaryStatic-xq"),
      ).toBeInTheDocument();
      expect(screen.getByText("Legacy")).toBeInTheDocument();
    });

    it("should render both badges when both beta and legacy are true", () => {
      const propsWithBoth = { ...defaultProps, beta: true, legacy: true };

      render(<SidebarDraggableComponent {...propsWithBoth} />);

      expect(screen.getByTestId("badge-purpleStatic-xq")).toBeInTheDocument();
      expect(
        screen.getByTestId("badge-secondaryStatic-xq"),
      ).toBeInTheDocument();
      expect(screen.getByText("Beta")).toBeInTheDocument();
      expect(screen.getByText("Legacy")).toBeInTheDocument();
    });

    it("should not render badges when neither beta nor legacy are true", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.queryByTestId("badge-purpleStatic-xq"),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByTestId("badge-secondaryStatic-xq"),
      ).not.toBeInTheDocument();
    });
  });

  describe("Disabled State", () => {
    it("should handle disabled state correctly", () => {
      const propsWithDisabled = {
        ...defaultProps,
        disabled: true,
        disabledTooltip: "This component is disabled",
      };

      render(<SidebarDraggableComponent {...propsWithDisabled} />);

      expect(
        screen
          .getAllByTestId("tooltip")
          .map((tooltip) => tooltip.getAttribute("data-content"))
          .filter(Boolean),
      ).toEqual(["This component is disabled"]);
      expect(
        screen.queryByTestId("add-component-button-test-component"),
      ).not.toBeInTheDocument();
    });

    it("should not show add button when disabled", () => {
      const propsWithDisabled = { ...defaultProps, disabled: true };

      render(<SidebarDraggableComponent {...propsWithDisabled} />);

      expect(
        screen.queryByTestId("add-component-button-test-component"),
      ).not.toBeInTheDocument();
    });

    it("should show no tooltip content when not disabled", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getAllByTestId("tooltip")[0]).not.toHaveAttribute(
        "data-content",
      );
    });

    it("should not set pointer-events-none on the disabled row, so its tooltip stays hoverable", () => {
      // Regression test: `pointer-events-none` makes an element (and its
      // subtree) unreachable by real mouse hover, which silently defeats
      // the ShadTooltip trigger attached to this same row and permanently
      // hides `disabledTooltip` from mouse users.
      const propsWithDisabled = {
        ...defaultProps,
        disabled: true,
        disabledTooltip: "Test component already added",
      };

      render(<SidebarDraggableComponent {...propsWithDisabled} />);

      const row = screen.getByTestId("testsection_test component_draggable");
      expect(row.className).not.toContain("pointer-events-none");
    });

    it("should not call addComponent on Enter/Space when disabled", () => {
      const propsWithDisabled = { ...defaultProps, disabled: true };
      render(<SidebarDraggableComponent {...propsWithDisabled} />);

      const container = screen.getByTestId(/testsectiontest component/i);
      fireEvent.keyDown(container, { key: "Enter" });
      fireEvent.keyDown(container, { key: " " });

      expect(mockAddComponentFn).not.toHaveBeenCalled();
    });

    it("should not be draggable when disabled", () => {
      const propsWithDisabled = { ...defaultProps, disabled: true };
      render(<SidebarDraggableComponent {...propsWithDisabled} />);

      const container = screen.getByTestId(/testsectiontest component/i);
      expect(container).toHaveAttribute("draggable", "false");
    });
  });

  describe("Error State", () => {
    it("should handle error state correctly", () => {
      const propsWithError = { ...defaultProps, error: true };

      render(<SidebarDraggableComponent {...propsWithError} />);

      const draggableDiv = screen.getByTestId(/testsectiontest component/i);
      expect(draggableDiv).toHaveAttribute("draggable", "false");
    });

    it("should be draggable when no error", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const draggableDiv = screen.getByTestId(/testsectiontest component/i);
      expect(draggableDiv).toHaveAttribute("draggable", "true");
    });
  });

  describe("Drag and Drop", () => {
    it("should call onDragStart when dragging starts", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const draggableDiv = screen.getByTestId(/testsectiontest component/i);
      fireEvent.dragStart(draggableDiv);

      expect(mockOnDragStart).toHaveBeenCalledTimes(1);
    });

    it("should handle drag end correctly", () => {
      // Mock document methods
      const mockRemoveChild = jest.fn();
      const mockGetElementsByClassName = jest
        .fn()
        .mockReturnValue([document.createElement("div")]);
      Object.defineProperty(document, "getElementsByClassName", {
        value: mockGetElementsByClassName,
        writable: true,
      });
      Object.defineProperty(document.body, "removeChild", {
        value: mockRemoveChild,
        writable: true,
      });

      render(<SidebarDraggableComponent {...defaultProps} />);

      const draggableDiv = screen.getByTestId(/testsectiontest component/i);
      fireEvent.dragEnd(draggableDiv);

      expect(mockGetElementsByClassName).toHaveBeenCalledWith(
        "cursor-grabbing",
      );
    });

    it("should not be draggable when error is true", () => {
      const propsWithError = { ...defaultProps, error: true };
      render(<SidebarDraggableComponent {...propsWithError} />);

      const draggableDiv = screen.getByTestId(/testsectiontest component/i);
      expect(draggableDiv).toHaveAttribute("draggable", "false");
    });
  });

  describe("Add Component Functionality", () => {
    it("should call addComponent when add button is clicked", async () => {
      const user = userEvent.setup();
      render(<SidebarDraggableComponent {...defaultProps} />);

      const addButton = screen.getByTestId(
        "add-component-button-test-component",
      );
      await user.click(addButton);

      expect(mockAddComponentFn).toHaveBeenCalledWith(
        mockAPIClass,
        "test-component",
      );
    });

    it("should call addComponent when Enter key is pressed", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const container = screen.getByTestId(/testsectiontest component/i);
      fireEvent.keyDown(container, { key: "Enter" });

      expect(mockAddComponentFn).toHaveBeenCalledWith(
        mockAPIClass,
        "test-component",
      );
    });

    it("should call addComponent when Space key is pressed", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const container = screen.getByTestId(/testsectiontest component/i);
      fireEvent.keyDown(container, { key: " " });

      expect(mockAddComponentFn).toHaveBeenCalledWith(
        mockAPIClass,
        "test-component",
      );
    });

    it("should not call addComponent for other keys", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const container = screen.getByTestId(/testsectiontest component/i);
      fireEvent.keyDown(container, { key: "Escape" });

      expect(mockAddComponentFn).not.toHaveBeenCalled();
    });
  });

  describe("Context Menu and Select", () => {
    it("should handle context menu capture", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const container = screen.getByTestId(
        "testsection_test component_draggable",
      );
      fireEvent.contextMenu(container);

      // We can't easily verify the context menu state, but ensure no error occurs
      expect(container).toBeInTheDocument();
    });

    it("should render select content with download option", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getByTestId("select-item-download")).toBeInTheDocument();
      expect(screen.getByTestId("icon-Download")).toBeInTheDocument();
    });

    it("should render delete option when not official", () => {
      const propsNotOfficial = { ...defaultProps, official: false };
      render(<SidebarDraggableComponent {...propsNotOfficial} />);

      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();
      expect(screen.getByText("Delete")).toBeInTheDocument();
      expect(screen.getByTestId("icon-Trash2")).toBeInTheDocument();
    });

    it("should not render delete option when official", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.queryByTestId("draggable-component-menu-delete"),
      ).not.toBeInTheDocument();
    });
  });

  describe("Style and Classes", () => {
    it("should apply correct border color", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const draggableDiv = screen.getByTestId(/testsectiontest component/i);
      expect(draggableDiv).toHaveStyle({ borderLeftColor: "#FF0000" });
    });

    it("should have correct tabIndex", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const container = screen.getByTestId(/testsectiontest component/i);
      expect(container).toHaveAttribute("tabIndex", "0");
    });

    it("should expose role=button and an accessible name on the draggable content, not the outer wrapper", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const content = screen.getByTestId(/testsectiontest component/i);
      expect(content).toHaveAttribute("role", "button");
      expect(content).toHaveAttribute(
        "aria-label",
        "Add Test Component to canvas",
      );

      // The outer wrapper must NOT carry role=button, since it also contains
      // the SelectTrigger (role=combobox) — an interactive descendant is
      // invalid inside a button-role element (IBM aria_descendant_valid).
      const outerWrapper = screen.getByTestId(
        "testsection_test component_draggable",
      );
      expect(outerWrapper).not.toHaveAttribute("role");
      expect(outerWrapper).not.toHaveAttribute("tabIndex");
    });

    // WCAG 2.5.3 Label in Name (LE-2235): the badge is visible text, so the
    // accessible name must contain "<name> Beta" / "<name> Legacy".
    it("includes the Beta / Legacy badge text in the accessible name", () => {
      const { rerender } = render(
        <SidebarDraggableComponent {...defaultProps} beta />,
      );
      expect(screen.getByTestId(/testsectiontest component/i)).toHaveAttribute(
        "aria-label",
        "Add Test Component Beta to canvas",
      );
      expect(
        screen.getByTestId("add-component-button-test-component"),
      ).toHaveAttribute("aria-label", "Add Test Component Beta to canvas");

      rerender(<SidebarDraggableComponent {...defaultProps} legacy />);
      expect(screen.getByTestId(/testsectiontest component/i)).toHaveAttribute(
        "aria-label",
        "Add Test Component Legacy to canvas",
      );
    });

    it("should have add button with tabIndex -1", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const addButton = screen.getByTestId(
        "add-component-button-test-component",
      );
      expect(addButton).toHaveAttribute("tabIndex", "-1");
    });

    it("should have select trigger with tabIndex -1", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getByTestId("select-trigger")).toHaveAttribute(
        "tabIndex",
        "-1",
      );
    });
  });

  describe("Props Handling", () => {
    it("should handle different section names", () => {
      const propsWithDifferentSection = {
        ...defaultProps,
        sectionName: "CustomSection",
      };

      render(<SidebarDraggableComponent {...propsWithDifferentSection} />);

      expect(
        screen.getByTestId(/customsectiontest component/i),
      ).toBeInTheDocument();
      expect(
        screen.getByTestId(/customsection_test component_draggable/i),
      ).toBeInTheDocument();
    });

    it("should handle different display names", () => {
      const propsWithDifferentName = {
        ...defaultProps,
        display_name: "My Custom Component",
      };

      render(<SidebarDraggableComponent {...propsWithDifferentName} />);

      expect(screen.getByText("My Custom Component")).toBeInTheDocument();
      expect(
        screen.getByTestId("add-component-button-my-custom-component"),
      ).toBeInTheDocument();
    });

    it("should handle different icons", () => {
      const propsWithDifferentIcon = {
        ...defaultProps,
        icon: "CustomIcon",
      };

      render(<SidebarDraggableComponent {...propsWithDifferentIcon} />);

      expect(
        screen.getByTestId("forwarded-icon-CustomIcon"),
      ).toBeInTheDocument();
    });

    it("should handle different colors", () => {
      const propsWithDifferentColor = {
        ...defaultProps,
        color: "#00FF00",
      };

      render(<SidebarDraggableComponent {...propsWithDifferentColor} />);

      const draggableDiv = screen.getByTestId(/testsectiontest component/i);
      expect(draggableDiv).toHaveStyle({ borderLeftColor: "#00FF00" });
    });
  });

  describe("Component Structure", () => {
    it("should have correct DOM hierarchy", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const select = screen.getByTestId("select");
      const tooltips = screen.getAllByTestId("tooltip");
      const draggableContainer = screen.getByTestId(
        "testsection_test component_draggable",
      );
      const draggableDiv = screen.getByTestId(/testsectiontest component/i);

      expect(select).toContainElement(tooltips[0]);
      expect(tooltips[0]).toContainElement(draggableContainer);
      expect(draggableContainer).toContainElement(draggableDiv);
    });

    it("should contain all expected child elements", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getByTestId("forwarded-icon-TestIcon")).toBeInTheDocument();
      expect(screen.getByText("Test Component")).toBeInTheDocument();
      expect(
        screen.getByTestId("add-component-button-test-component"),
      ).toBeInTheDocument();
      expect(screen.getByTestId("select-content")).toBeInTheDocument();
    });
  });

  describe("Edge Cases", () => {
    it("should handle empty display name", () => {
      const propsWithEmptyName = {
        ...defaultProps,
        display_name: "",
      };

      render(<SidebarDraggableComponent {...propsWithEmptyName} />);

      expect(screen.getByTestId("display-name")).toHaveTextContent("");
    });

    it("should handle missing color", () => {
      const propsWithoutColor = {
        ...defaultProps,
        color: "",
      };

      expect(() => {
        render(<SidebarDraggableComponent {...propsWithoutColor} />);
      }).not.toThrow();
    });

    it("should handle missing onDragStart", () => {
      const propsWithoutDragStart = {
        ...defaultProps,
        onDragStart: jest.fn(),
      };

      expect(() => {
        render(<SidebarDraggableComponent {...propsWithoutDragStart} />);
      }).not.toThrow();
    });

    it("should handle complex component combinations", () => {
      const complexProps = {
        ...defaultProps,
        beta: true,
        legacy: true,
        disabled: true,
        error: true,
        official: false,
        disabledTooltip: "Complex disabled state",
      };

      render(<SidebarDraggableComponent {...complexProps} />);

      expect(screen.getByTestId("badge-purpleStatic-xq")).toBeInTheDocument();
      expect(
        screen.getByTestId("badge-secondaryStatic-xq"),
      ).toBeInTheDocument();
      expect(
        screen.queryByTestId("add-component-button-test-component"),
      ).not.toBeInTheDocument();
      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();
    });
  });

  describe("Tooltip Integration", () => {
    it("should show disabled tooltip when disabled", () => {
      const propsWithDisabledTooltip = {
        ...defaultProps,
        disabled: true,
        disabledTooltip: "This feature is disabled",
      };

      render(<SidebarDraggableComponent {...propsWithDisabledTooltip} />);

      const tooltips = screen.getAllByTestId("tooltip");
      expect(
        tooltips.some(
          (t) => t.getAttribute("data-content") === "This feature is disabled",
        ),
      ).toBe(true);
    });

    it("should show component name in inner tooltip", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const tooltips = screen.getAllByTestId("tooltip");
      expect(tooltips.length).toBeGreaterThan(0);
    });
  });

  describe("Select Positioning", () => {
    it("should render select content with correct positioning", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      const selectContent = screen.getByTestId("select-content");
      expect(selectContent).toHaveAttribute("data-position", "popper");
      expect(selectContent).toHaveAttribute("data-side", "bottom");
      expect(selectContent).toHaveAttribute("data-side-offset", "-25");
    });
  });

  describe("OnDelete Behavior", () => {
    it("should call onDelete prop when delete is selected and onDelete is provided", async () => {
      const mockOnDelete = jest.fn();
      const propsWithOnDelete = {
        ...defaultProps,
        onDelete: mockOnDelete,
        official: true, // Even with official=true, delete should show when onDelete is provided
      };

      render(<SidebarDraggableComponent {...propsWithOnDelete} />);

      // Verify delete option is shown when onDelete is provided
      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();

      // Click on the delete option to trigger the onValueChange
      const deleteItem = screen.getByTestId("draggable-component-menu-delete");
      fireEvent.click(deleteItem);

      // Verify that our custom onDelete function was called
      expect(mockOnDelete).toHaveBeenCalledTimes(1);
    });

    it("should render delete option when onDelete prop is provided even if official is true", () => {
      const mockOnDelete = jest.fn();
      const propsWithOnDeleteAndOfficial = {
        ...defaultProps,
        onDelete: mockOnDelete,
        official: true,
      };

      render(<SidebarDraggableComponent {...propsWithOnDeleteAndOfficial} />);

      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();
      expect(screen.getByText("Delete")).toBeInTheDocument();
      expect(screen.getByTestId("icon-Trash2")).toBeInTheDocument();
    });

    it("should render delete option when official is false even without onDelete", () => {
      const propsNotOfficial = {
        ...defaultProps,
        official: false,
        onDelete: undefined,
      };

      render(<SidebarDraggableComponent {...propsNotOfficial} />);

      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();
      expect(screen.getByText("Delete")).toBeInTheDocument();
      expect(screen.getByTestId("icon-Trash2")).toBeInTheDocument();
    });

    it("should not render delete option when official is true and no onDelete is provided", () => {
      const propsOfficialWithoutOnDelete = {
        ...defaultProps,
        official: true,
        onDelete: undefined,
      };

      render(<SidebarDraggableComponent {...propsOfficialWithoutOnDelete} />);

      expect(
        screen.queryByTestId("draggable-component-menu-delete"),
      ).not.toBeInTheDocument();
    });

    it("should render delete option when both onDelete is provided and official is false", () => {
      const mockOnDelete = jest.fn();
      const propsWithBothConditions = {
        ...defaultProps,
        onDelete: mockOnDelete,
        official: false,
      };

      render(<SidebarDraggableComponent {...propsWithBothConditions} />);

      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();
      expect(screen.getByText("Delete")).toBeInTheDocument();
      expect(screen.getByTestId("icon-Trash2")).toBeInTheDocument();
    });

    it("should handle onDelete prop being undefined gracefully", () => {
      const propsWithUndefinedOnDelete = {
        ...defaultProps,
        onDelete: undefined,
        official: false, // Make delete option visible
      };

      expect(() => {
        render(<SidebarDraggableComponent {...propsWithUndefinedOnDelete} />);
      }).not.toThrow();

      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();
    });

    it("should prioritize onDelete over default flow deletion when onDelete is provided", async () => {
      const mockOnDelete = jest.fn();

      const propsWithOnDelete = {
        ...defaultProps,
        onDelete: mockOnDelete,
        official: false,
        display_name: "Test Flow", // This exists in the mocked flows
      };

      render(<SidebarDraggableComponent {...propsWithOnDelete} />);

      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();

      // Click on the delete option
      const deleteItem = screen.getByTestId("draggable-component-menu-delete");
      fireEvent.click(deleteItem);

      // Verify that our custom onDelete function was called and deleteFlow was NOT called
      expect(mockOnDelete).toHaveBeenCalledTimes(1);
      expect(mockDeleteFlow).not.toHaveBeenCalled();
    });

    it("should use default flow deletion when onDelete is not provided", async () => {
      const propsWithoutOnDelete = {
        ...defaultProps,
        onDelete: undefined,
        official: false,
        display_name: "Test Flow", // This exists in the mocked flows
      };

      render(<SidebarDraggableComponent {...propsWithoutOnDelete} />);

      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();

      // Click on the delete option
      const deleteItem = screen.getByTestId("draggable-component-menu-delete");
      fireEvent.click(deleteItem);

      // Verify that the default deleteFlow function was called
      expect(mockDeleteFlow).toHaveBeenCalledTimes(1);
      expect(mockDeleteFlow).toHaveBeenCalledWith({ id: "flow1" }); // Based on our mocked flows
    });

    it("should not call deleteFlow when onDelete is not provided and flow is not found", async () => {
      const propsWithNonExistentFlow = {
        ...defaultProps,
        onDelete: undefined,
        official: false,
        display_name: "Non-existent Flow", // This doesn't exist in our mocked flows
      };

      render(<SidebarDraggableComponent {...propsWithNonExistentFlow} />);

      expect(
        screen.getByTestId("draggable-component-menu-delete"),
      ).toBeInTheDocument();

      // Click on the delete option
      const deleteItem = screen.getByTestId("draggable-component-menu-delete");
      fireEvent.click(deleteItem);

      // Verify that deleteFlow was not called since flow was not found
      expect(mockDeleteFlow).not.toHaveBeenCalled();
    });
  });

  describe("pending permission check", () => {
    // The add path refuses to run while the flow permission query resolves.
    // Without gating the affordance too, the control looks and behaves like a
    // working one and the click is discarded with nothing reported (LE-2176).
    it("should disable the add button while the check is pending", () => {
      mockPermissionPending = true;

      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.getByTestId("add-component-button-test-component"),
      ).toBeDisabled();
    });

    it("should keep the add button in place, not remove it", () => {
      // A constraint violation is a verdict and hides the button; a pending
      // check is transient, so removing it would make the row jump twice.
      mockPermissionPending = true;

      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.getByTestId("add-component-button-test-component"),
      ).toBeInTheDocument();
    });

    it("should stop the row from being dragged while the check is pending", () => {
      mockPermissionPending = true;

      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getByTestId(/testsectiontest component/i)).toHaveAttribute(
        "draggable",
        "false",
      );
    });

    it("should not add on double click while the check is pending", () => {
      mockPermissionPending = true;

      render(<SidebarDraggableComponent {...defaultProps} />);
      fireEvent.doubleClick(screen.getByTestId(/testsectiontest component/i));

      expect(mockAddComponentFn).not.toHaveBeenCalled();
    });

    it("should not add on Enter while the check is pending", () => {
      mockPermissionPending = true;

      render(<SidebarDraggableComponent {...defaultProps} />);
      fireEvent.keyDown(screen.getByTestId(/testsectiontest component/i), {
        key: "Enter",
      });

      expect(mockAddComponentFn).not.toHaveBeenCalled();
    });

    it("should explain the wait in the tooltip", () => {
      mockPermissionPending = true;

      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getAllByTestId("tooltip")[0]).toHaveAttribute(
        "data-content",
        "Checking permissions...",
      );
    });

    it("should keep the placement-constraint reason when both apply", () => {
      // The constraint is the durable reason and must win: telling the user to
      // wait would be wrong, since the item stays disabled after the check.
      mockPermissionPending = true;

      render(
        <SidebarDraggableComponent
          {...defaultProps}
          disabled={true}
          disabledTooltip="This component is disabled"
        />,
      );

      expect(screen.getAllByTestId("tooltip")[0]).toHaveAttribute(
        "data-content",
        "This component is disabled",
      );
      expect(
        screen.queryByTestId("add-component-button-test-component"),
      ).not.toBeInTheDocument();
    });

    it("should add normally once the check resolves", () => {
      mockPermissionPending = false;

      render(<SidebarDraggableComponent {...defaultProps} />);
      fireEvent.click(
        screen.getByTestId("add-component-button-test-component"),
      );

      expect(mockAddComponentFn).toHaveBeenCalledWith(
        defaultProps.apiClass,
        defaultProps.itemName,
      );
      expect(screen.getByTestId(/testsectiontest component/i)).toHaveAttribute(
        "draggable",
        "true",
      );
    });
  });

  describe("denied permission", () => {
    // The denied half never resolves: a read-only collaborator would otherwise
    // see a fully interactive sidebar whose every add is discarded, forever.
    it("should disable the add button when write is denied", () => {
      mockPermissionDenied = true;

      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.getByTestId("add-component-button-test-component"),
      ).toBeDisabled();
    });

    it("should stop the row from being dragged when write is denied", () => {
      mockPermissionDenied = true;

      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getByTestId(/testsectiontest component/i)).toHaveAttribute(
        "draggable",
        "false",
      );
    });

    it("should not add on double click when write is denied", () => {
      mockPermissionDenied = true;

      render(<SidebarDraggableComponent {...defaultProps} />);
      fireEvent.doubleClick(screen.getByTestId(/testsectiontest component/i));

      expect(mockAddComponentFn).not.toHaveBeenCalled();
    });

    it("should say the access is read-only, not that it is still checking", () => {
      // Naming it "checking" would be a lie: the query already answered.
      mockPermissionDenied = true;

      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(screen.getAllByTestId("tooltip")[0]).toHaveAttribute(
        "data-content",
        "Read-only access",
      );
    });

    it("should keep the placement-constraint reason when both apply", () => {
      mockPermissionDenied = true;

      render(
        <SidebarDraggableComponent
          {...defaultProps}
          disabled={true}
          disabledTooltip="This component is disabled"
        />,
      );

      expect(screen.getAllByTestId("tooltip")[0]).toHaveAttribute(
        "data-content",
        "This component is disabled",
      );
    });
  });
  describe("connection hint", () => {
    const HINT =
      "Needs a Slack connection. Add one from the component after you place it.";
    // The focusable row content, not the hover-only "+" button next to it.
    const addButton = () => screen.getByTestId(/testsectiontest component/i);

    it("marks the row with a connection icon and keeps it addable", () => {
      render(
        <SidebarDraggableComponent {...defaultProps} connectionHint={HINT} />,
      );

      expect(screen.getByTestId("forwarded-icon-Plug")).toBeInTheDocument();
      expect(screen.getAllByTestId("tooltip")[0]).toHaveAttribute(
        "data-content",
        HINT,
      );
      const content = screen.getByTestId(/testsectiontest component/i);
      expect(content).toHaveAttribute("draggable", "true");
      expect(content).not.toHaveAttribute("aria-disabled");
      fireEvent.keyDown(content, { key: "Enter" });
      expect(mockAddComponentFn).toHaveBeenCalledWith(
        defaultProps.apiClass,
        defaultProps.itemName,
      );
    });

    it("gives a keyboard user the hint as the button's description", () => {
      render(
        <SidebarDraggableComponent {...defaultProps} connectionHint={HINT} />,
      );

      expect(addButton()).toHaveAccessibleDescription(HINT);
    });

    it("puts the connection icon after a trigger's lightning marker", () => {
      // A trigger keeps one trigger indicator; the connection icon is a
      // separate note in the same slot.
      const trigger = {
        ...mockAPIClass,
        metadata: { trigger_kind: "slack.message" },
      } as unknown as typeof mockAPIClass;
      render(
        <SidebarDraggableComponent
          {...defaultProps}
          apiClass={trigger}
          connectionHint={HINT}
        />,
      );

      const lightning = screen.getByTestId("forwarded-icon-Zap");
      const plug = screen.getByTestId("forwarded-icon-Plug");
      expect(screen.getAllByTestId("forwarded-icon-Zap")).toHaveLength(1);
      expect(
        lightning.compareDocumentPosition(plug) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    });

    it("does not mark a row that needs nothing", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(
        screen.queryByTestId("forwarded-icon-Plug"),
      ).not.toBeInTheDocument();
      expect(addButton()).not.toHaveAttribute("aria-describedby");
    });

    it("yields to the reason a disabled row cannot be added", () => {
      render(
        <SidebarDraggableComponent
          {...defaultProps}
          connectionHint={HINT}
          disabled
          disabledTooltip="Blocked by your organization's catalog policy"
        />,
      );

      expect(
        screen.queryByTestId("forwarded-icon-Plug"),
      ).not.toBeInTheDocument();
      expect(addButton()).toHaveAccessibleDescription(
        "Blocked by your organization's catalog policy",
      );
    });

    it("yields to read-only access", () => {
      mockPermissionDenied = true;

      render(
        <SidebarDraggableComponent {...defaultProps} connectionHint={HINT} />,
      );

      expect(
        screen.queryByTestId("forwarded-icon-Plug"),
      ).not.toBeInTheDocument();
      expect(addButton()).toHaveAccessibleDescription("Read-only access");
    });

    it("should_have_no_axe_violations_with_a_hint", async () => {
      const { container } = render(
        <SidebarDraggableComponent {...defaultProps} connectionHint={HINT} />,
      );

      expect(await axe(container)).toHaveNoViolations();
    });
  });

  describe("unavailable reason for assistive technology", () => {
    // The tooltip hangs off the outer row, which is not focusable. The focused
    // button must carry the reason itself, or a screen reader hears only
    // "Add ... to canvas" and never why nothing happens.
    // The focusable row content, not the hover-only "+" button next to it.
    const addButton = () => screen.getByTestId(/testsectiontest component/i);

    it("describes a catalog block on the focusable button", () => {
      render(
        <SidebarDraggableComponent
          {...defaultProps}
          disabled
          disabledTooltip="Blocked by your organization's catalog policy"
        />,
      );

      expect(addButton()).toHaveAccessibleDescription(
        "Blocked by your organization's catalog policy",
      );
      expect(addButton()).toHaveAttribute("aria-disabled", "true");
    });

    it("describes a placement constraint on the focusable button", () => {
      render(
        <SidebarDraggableComponent
          {...defaultProps}
          disabled
          disabledTooltip="Chat input already added"
        />,
      );

      expect(addButton()).toHaveAccessibleDescription(
        "Chat input already added",
      );
      expect(addButton()).toHaveAttribute("aria-disabled", "true");
    });

    it("describes a pending permission check", () => {
      mockPermissionPending = true;

      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(addButton()).toHaveAccessibleDescription(
        "Checking permissions...",
      );
      expect(addButton()).toHaveAttribute("aria-disabled", "true");
    });

    it("leaves an available row without a description or aria-disabled", () => {
      render(<SidebarDraggableComponent {...defaultProps} />);

      expect(addButton()).not.toHaveAttribute("aria-describedby");
      expect(addButton()).not.toHaveAttribute("aria-disabled");
    });

    it("should_have_no_axe_violations_when_disabled", async () => {
      const { container } = render(
        <SidebarDraggableComponent
          {...defaultProps}
          disabled
          disabledTooltip="Blocked by your organization's catalog policy"
        />,
      );

      expect(await axe(container)).toHaveNoViolations();
    });
  });
});
