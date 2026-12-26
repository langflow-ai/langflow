import { act, fireEvent, render, screen } from "@testing-library/react";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { RunErrorNotice } from "../run-error-notice";

jest.mock("@/components/common/genericIconComponent", () => {
  const Icon = ({ name }: { name: string }) => (
    <span data-testid={`icon-${name}`} />
  );
  return { __esModule: true, default: Icon, ForwardedIconComponent: Icon };
});

const showError = (message: string, flowId = "flow-1") =>
  usePlaygroundStore.setState({ runError: { flowId, message } });

describe("RunErrorNotice", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    useFlowsManagerStore.setState({ currentFlowId: "flow-1" });
    usePlaygroundStore.setState({ runError: null });
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("should_stay_visible_past_the_alert_timeout_until_dismissed", () => {
    showError("Too many runs in a short time.");
    render(<RunErrorNotice />);

    // The toast for the same error closes after about 5.5s.
    act(() => {
      jest.advanceTimersByTime(10_000);
    });
    const notice = screen.getByRole("alert");
    expect(notice).toHaveTextContent("Workflow run failed");
    expect(notice).toHaveTextContent("Too many runs in a short time.");

    fireEvent.click(
      screen.getByRole("button", { name: "Dismiss notification" }),
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(usePlaygroundStore.getState().runError).toBeNull();
  });

  it("should_disappear_when_a_new_send_clears_the_error", () => {
    showError("Refused.");
    render(<RunErrorNotice />);

    act(() => {
      usePlaygroundStore.getState().setRunError(null);
    });

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("should_not_show_an_error_from_another_flow", () => {
    showError("Refused in another flow.", "another-flow");
    render(<RunErrorNotice />);

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it.each(["", "   \n "])("should_render_nothing_for_%p", (message) => {
    showError(message);
    const { container } = render(<RunErrorNotice />);

    expect(container).toBeEmptyDOMElement();
  });

  it("should_wrap_a_long_unbroken_reason_and_cap_its_height", () => {
    showError("x".repeat(400));
    render(<RunErrorNotice />);

    const text = screen.getByTestId("run-error-notice-text");
    expect(text).toHaveClass("[overflow-wrap:anywhere]", "max-h-60");
    expect(text).toHaveClass("overflow-y-auto");
    expect(text.parentElement).toHaveClass("min-w-0");
  });

  it("should_keep_line_breaks_and_render_markup_as_text", () => {
    showError("\nWorkflow execution failed.\n<b>Ask its owner.</b>\n");
    render(<RunErrorNotice />);

    const text = screen.getByTestId("run-error-notice-text");
    expect(text).toHaveClass("whitespace-pre-line");
    expect(text.textContent).toBe(
      "Workflow execution failed.\n<b>Ask its owner.</b>",
    );
    expect(text.querySelector("b")).toBeNull();
  });
});
