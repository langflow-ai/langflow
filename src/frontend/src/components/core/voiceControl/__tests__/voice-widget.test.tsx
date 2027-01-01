import { act, fireEvent, render, screen } from "@testing-library/react";
import { axe } from "jest-axe";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useUtilityStore } from "@/stores/utilityStore";
import { useVoiceControlStore } from "@/stores/voiceControlStore";
import { VoiceHeaderButton } from "../VoiceHeaderButton";
import { VoiceWidget } from "../VoiceWidget";

const start = jest.fn();
const end = jest.fn();
const answerReview = jest.fn();

jest.mock("../use-voice-control", () => ({
  useVoiceControl: () => ({ start, end, answerReview, held: false }),
}));

// The shared test setup replaces the tooltip; these tests need the real one.
jest.mock("@/components/common/shadTooltipComponent", () =>
  jest.requireActual("@/components/common/shadTooltipComponent"),
);

jest.mock("../VoiceModelMenu", () => ({ VoiceModelMenu: () => null }));

jest.mock("../use-voice-available", () => ({ useVoiceAvailable: () => true }));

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

  it("puts the keyboard on Cancel and gives it back after the answer", () => {
    show();
    const outside = document.body.appendChild(document.createElement("button"));
    outside.focus();
    const ask = (id: number) =>
      act(() =>
        store.patch({
          status: "live",
          review: { id, action: "delete flow", shownAt: 0 },
        }),
      );
    ask(1);
    expect(screen.getByTestId("voice-control-decline")).toHaveFocus();
    act(() => store.patch({ review: null }));
    expect(outside).toHaveFocus();

    ask(2);
    outside.remove();
    act(() => store.patch({ review: null }));
    expect(screen.getByTestId("voice-control-orb")).toHaveFocus();
  });

  it("draws each review anew, so a press never carries over", () => {
    show();
    const ask = (id: number) =>
      act(() =>
        store.patch({
          status: "live",
          review: { id, action: "delete flow", shownAt: 0 },
        }),
      );
    ask(1);
    const first = screen.getByTestId("voice-control-approve");
    ask(2);
    expect(screen.getByTestId("voice-control-approve")).not.toBe(first);
  });

  it("gives the keyboard to the orb it brings back", () => {
    act(() => {
      useUtilityStore.setState({ voiceControlEnabled: true });
      store.setDismissed(true);
    });
    render(
      <TooltipProvider>
        <VoiceHeaderButton />
        <VoiceWidget />
      </TooltipProvider>,
    );
    fireEvent.click(screen.getByTestId("voice-control-show"), { detail: 0 });
    expect(screen.getByTestId("voice-control-orb")).toHaveFocus();
  });

  it("explains itself on keyboard focus, not when the window comes back", () => {
    show();
    const orb = screen.getByTestId("voice-control-orb");
    act(() => orb.focus());
    expect(screen.getByRole("tooltip")).toBeInTheDocument();

    // Leaving the window blurs the orb but keeps it as the active element.
    fireEvent.blur(orb);
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    fireEvent.focus(orb);
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  });

  it("hides even when the browser stores nothing", () => {
    const full = jest
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new DOMException("full", "QuotaExceededError");
      });
    show();
    fireEvent.click(screen.getByTestId("voice-control-hide"));
    expect(screen.queryByTestId("voice-control")).not.toBeInTheDocument();
    full.mockRestore();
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

  describe("the hint", () => {
    const hint = () => screen.queryByTestId("voice-control-hint");
    const wait = () => act(() => jest.advanceTimersByTime(2500));

    beforeEach(() => {
      jest.useFakeTimers();
      localStorage.clear();
      useVoiceControlStore.setState({ discovered: false });
    });

    afterEach(() => jest.useRealTimers());

    it("never comes back after the person closes it", () => {
      const first = show();
      expect(hint()).not.toBeInTheDocument();
      wait();
      expect(hint()).toBeInTheDocument();
      fireEvent.click(screen.getByTestId("voice-control-hint-dismiss"));
      expect(hint()).not.toBeInTheDocument();
      expect(localStorage.getItem("langflow-voice-discovered")).toBe("true");
      expect(screen.getByTestId("voice-control-orb")).toBeInTheDocument();

      first.unmount();
      show();
      wait();
      expect(hint()).not.toBeInTheDocument();
    });

    it("leaves once the assistant is used", () => {
      show();
      wait();
      act(() => store.patch({ status: "live" }));
      expect(hint()).not.toBeInTheDocument();
      expect(localStorage.getItem("langflow-voice-discovered")).toBe("true");
    });

    it("has no accessibility violations", async () => {
      const { container } = show();
      wait();
      jest.useRealTimers();
      expect(hint()).toBeInTheDocument();
      expect(await axe(container)).toHaveNoViolations();
    });
  });
});
