import { act, fireEvent, render, screen } from "@testing-library/react";
import { axe } from "jest-axe";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useVoiceControlStore } from "@/stores/voiceControlStore";
import { VoiceWidget } from "../VoiceWidget";

const start = jest.fn();
const end = jest.fn();
const answerReview = jest.fn();

jest.mock("../use-voice-control", () => ({
  useVoiceControl: () => ({ start, end, answerReview, held: false }),
}));

const store = useVoiceControlStore.getState();
const show = () =>
  render(
    <TooltipProvider>
      <VoiceWidget />
    </TooltipProvider>,
  );

describe("VoiceWidget", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    store.reset();
    store.setDismissed(false);
    window.matchMedia = jest.fn().mockReturnValue({ matches: true });
  });

  it("starts from the sleeping orb and ends from the lit one", async () => {
    const { container } = show();
    fireEvent.click(screen.getByTestId("voice-control-orb"));
    expect(start).toHaveBeenCalledTimes(1);
    expect(await axe(container)).toHaveNoViolations();

    act(() => store.patch({ status: "live" }));
    expect(screen.getByRole("status")).not.toBeEmptyDOMElement();
    fireEvent.click(screen.getByTestId("voice-control-orb"));
    expect(end).toHaveBeenCalledTimes(1);
  });

  it("shows only the orb, with no text box or microphone button", () => {
    store.patch({ status: "live", userText: "hello", assistantText: "hi" });
    show();
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByText("hello")).not.toBeInTheDocument();
  });

  it("asks before a destructive action", async () => {
    store.patch({
      status: "live",
      review: { id: 1, action: "delete flow: Sales", shownAt: 0 },
    });
    const { container } = show();
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Sales");
    fireEvent.click(screen.getByTestId("voice-control-approve"));
    expect(answerReview).toHaveBeenCalledWith(true);
    expect(await axe(container)).toHaveNoViolations();
  });

  it("remembers that the person hid it", () => {
    show();
    fireEvent.click(screen.getByTestId("voice-control-hide"));
    expect(screen.queryByTestId("voice-control")).not.toBeInTheDocument();
    expect(localStorage.getItem("langflow-voice-dismissed")).toBe("true");
  });

  it("says what went wrong", () => {
    store.reset("mic_denied");
    show();
    expect(screen.getByRole("alert")).not.toBeEmptyDOMElement();
  });
});
