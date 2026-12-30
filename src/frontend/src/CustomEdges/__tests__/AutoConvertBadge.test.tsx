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

  it("waits to explain itself until no card hides it", () => {
    const card = {
      id: "n1",
      type: "genericNode",
      position: { x: 0, y: 0 },
      measured: { width: 320, height: 200 },
    };
    useFlowStore.setState({ nodes: [card] as never });
    useAutoConvertStore.setState({ introEdgeId: "e1" });
    render(<Badge />);
    expect(popover()).toBeNull();

    const moved = { ...card, position: { x: 100, y: 0 } };
    act(() =>
      useFlowStore.setState({ nodes: [{ ...moved, dragging: true }] as never }),
    );
    expect(popover()).toBeNull();

    act(() => useFlowStore.setState({ nodes: [moved] as never }));
    expect(popover()).not.toBeNull();
    expect(screen.getByTestId("auto-convert-got-it")).toBeInTheDocument();
  });

  it("has no accessibility violations", async () => {
    useAutoConvertStore.setState({ introEdgeId: "e1" });
    const { baseElement } = render(<Badge />);

    expect(await axe(baseElement)).toHaveNoViolations();
  });
});
