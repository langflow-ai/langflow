import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { Switch } from "@/components/ui/switch";
import useShortcuts from "../use-shortcuts";

function SelectedNode({ handleCodeModal }: { handleCodeModal: () => void }) {
  const [toolMode, setToolMode] = useState(false);
  useShortcuts({ handleCodeModal });
  return (
    <div className="react-flow__node" tabIndex={0} data-testid="node">
      <Switch
        aria-label="Tool Mode"
        checked={toolMode}
        onCheckedChange={setToolMode}
      />
    </div>
  );
}

const renderNode = () => {
  const handleCodeModal = jest.fn();
  render(<SelectedNode handleCodeModal={handleCodeModal} />);
  return { handleCodeModal, toolModeSwitch: screen.getByRole("switch") };
};

describe("useShortcuts Space", () => {
  it("should_toggle_a_focused_switch_inside_the_node_on_space", async () => {
    const user = userEvent.setup();
    const { handleCodeModal, toolModeSwitch } = renderNode();

    toolModeSwitch.focus();
    await user.keyboard(" ");

    expect(toolModeSwitch).toHaveAttribute("aria-checked", "true");
    expect(handleCodeModal).not.toHaveBeenCalled();
  });

  it("should_toggle_the_switch_back_on_a_second_space", async () => {
    const user = userEvent.setup();
    const { toolModeSwitch } = renderNode();

    toolModeSwitch.focus();
    await user.keyboard(" ");
    expect(toolModeSwitch).toHaveAttribute("aria-checked", "true");
    await user.keyboard(" ");

    expect(toolModeSwitch).toHaveAttribute("aria-checked", "false");
  });

  it("should_open_the_code_shortcut_when_space_is_pressed_on_the_node", async () => {
    const user = userEvent.setup();
    const { handleCodeModal, toolModeSwitch } = renderNode();

    screen.getByTestId("node").focus();
    await user.keyboard(" ");

    expect(handleCodeModal).toHaveBeenCalledTimes(1);
    expect(toolModeSwitch).toHaveAttribute("aria-checked", "false");
  });

  it("should_open_the_code_shortcut_when_space_is_pressed_on_the_canvas", async () => {
    const user = userEvent.setup();
    const { handleCodeModal } = renderNode();

    (document.activeElement as HTMLElement | null)?.blur();
    await user.keyboard(" ");

    expect(handleCodeModal).toHaveBeenCalledTimes(1);
  });
});
