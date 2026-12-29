import { act, fireEvent, render, screen } from "@testing-library/react";
import useAutoConvertStore from "@/stores/autoConvertStore";
import useFlowStore from "@/stores/flowStore";
import { useTypesStore } from "@/stores/typesStore";
import { axe } from "@/utils/a11y-test";
import AutoConvertBadge from "../components/AutoConvertBadge";
import { useLingeringHover } from "../use-lingering-hover";

jest.mock("@xyflow/react", () => ({
  ...jest.requireActual("@xyflow/react"),
  EdgeLabelRenderer: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
}));

jest.mock("@/contexts/permissionsContext", () => ({
  useIsFlowReadOnly: () => false,
}));

function Badge() {
  const [isHovered, onHoverChange] = useLingeringHover();
  return (
    <AutoConvertBadge
      edgeId="e1"
      from="Table"
      to="Message"
      x={10}
      y={10}
      isHovered={isHovered}
      onHoverChange={onHoverChange}
    />
  );
}

const popover = () => screen.queryByTestId("auto-convert-popover");

beforeEach(() => {
  localStorage.clear();
  useAutoConvertStore.setState({ introSeen: false, introEdgeId: null });
  useFlowStore.setState({ currentFlow: undefined, nodes: [] });
  useTypesStore.setState({
    templates: { TypeConverterComponent: { display_name: "Type Convert" } },
  } as never);
});

describe("AutoConvertBadge", () => {
  it("explains the first conversion by itself, and only until dismissed", () => {
    useAutoConvertStore.setState({ introEdgeId: "e1" });
    render(<Badge />);

    fireEvent.click(screen.getByTestId("auto-convert-got-it"));

    expect(popover()).toBeNull();
    expect(localStorage.getItem("langflow_auto_convert_intro_seen")).toBe(
      "true",
    );

    fireEvent.click(screen.getByTestId("auto-convert-badge"));
    expect(popover()).not.toBeNull();
    expect(screen.queryByTestId("auto-convert-got-it")).toBeNull();
    expect(screen.getByTestId("auto-convert-insert")).toBeInTheDocument();
  });

  it("closes a moment after the pointer leaves, unless it was clicked", () => {
    jest.useFakeTimers();
    render(<Badge />);
    const badge = screen.getByTestId("auto-convert-badge");

    fireEvent.mouseEnter(badge);
    expect(popover()).not.toBeNull();
    fireEvent.mouseLeave(badge);
    act(() => jest.advanceTimersByTime(300));
    expect(popover()).toBeNull();

    fireEvent.mouseEnter(badge);
    fireEvent.click(badge);
    fireEvent.mouseLeave(badge);
    act(() => jest.advanceTimersByTime(300));
    expect(popover()).not.toBeNull();
    jest.useRealTimers();
  });

  it("can't insert a component into a locked flow", () => {
    useFlowStore.setState({ currentFlow: { locked: true } as never });
    render(<Badge />);
    fireEvent.click(screen.getByTestId("auto-convert-badge"));

    expect(popover()).not.toBeNull();
    expect(screen.queryByTestId("auto-convert-insert")).toBeNull();
  });

  it.each([
    ["on the toolbar of a selected node", { x: 0, y: 40 }, true, "z-[999]"],
    ["on a selected node", { x: 0, y: -50 }, true, "z-[1001]"],
    ["above a node that isn't selected", { x: 0, y: 40 }, false, "z-[1001]"],
    ["beside the toolbar", { x: 400, y: 40 }, true, "z-[1001]"],
  ])("picks its layer when %s", (_, position, selected, layer) => {
    const node = { id: "n1", position, selected, measured: { width: 320 } };
    useFlowStore.setState({ nodes: [node] as never });
    render(<Badge />);

    expect(screen.getByTestId("auto-convert-badge")).toHaveClass(layer);
  });

  it("has no accessibility violations", async () => {
    useAutoConvertStore.setState({ introEdgeId: "e1" });
    const { baseElement } = render(<Badge />);

    expect(await axe(baseElement)).toHaveNoViolations();
  });
});
