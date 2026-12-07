import { fireEvent, render, screen } from "@testing-library/react";
import { act } from "react";
import { useVoiceClipStore } from "@/components/core/voiceClip/voice-clip-store";
import useFlowStore from "@/stores/flowStore";
import type { AllNodeType } from "@/types/flow";
import NoInputView from "../no-input";

// Mock dependencies
jest.mock("@/components/ui/button", () => ({
  Button: ({
    children,
    onClick,
    className,
    ...props
  }: {
    children: React.ReactNode;
    onClick?: () => void;
    className?: string;
  } & Record<string, unknown>) => (
    <button onClick={onClick} className={className} {...props}>
      {children}
    </button>
  ),
}));

jest.mock("@/components/ui/loading", () => ({
  __esModule: true,
  default: ({ className }: { className?: string }) => (
    <div data-testid="loading" className={className} />
  ),
}));

describe("NoInputView", () => {
  const defaultProps = {
    isBuilding: false,
    sendMessage: jest.fn(),
    stopBuilding: jest.fn(),
  };

  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("renders Run Flow button when not building", () => {
    render(<NoInputView {...defaultProps} />);
    expect(screen.getByTestId("button-send")).toBeInTheDocument();
    expect(screen.getByText("Run Flow")).toBeInTheDocument();
  });

  it("renders Stop button with loading when building", () => {
    render(<NoInputView {...defaultProps} isBuilding={true} />);
    expect(screen.getByTestId("button-stop")).toBeInTheDocument();
    expect(screen.getByText("Stop")).toBeInTheDocument();
    expect(screen.getByTestId("loading")).toBeInTheDocument();
  });

  it("calls sendMessage when Run Flow button is clicked", () => {
    const sendMessage = jest.fn();
    render(<NoInputView {...defaultProps} sendMessage={sendMessage} />);
    fireEvent.click(screen.getByTestId("button-send"));
    expect(sendMessage).toHaveBeenCalledTimes(1);
  });

  it("calls stopBuilding when Stop button is clicked", () => {
    const stopBuilding = jest.fn();
    render(
      <NoInputView
        {...defaultProps}
        isBuilding={true}
        stopBuilding={stopBuilding}
      />,
    );
    fireEvent.click(screen.getByTestId("button-stop"));
    expect(stopBuilding).toHaveBeenCalledTimes(1);
  });

  it("displays instruction text with link to documentation", () => {
    render(<NoInputView {...defaultProps} />);
    expect(screen.getByText(/Add a/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Chat Input" });
    expect(link).toBeInTheDocument();
    expect(link).toHaveAttribute(
      "href",
      "https://docs.langflow.org/components-io#chat-input",
    );
    expect(link).toHaveAttribute("target", "_blank");
  });
});

describe("NoInputView voice run", () => {
  const props = {
    isBuilding: false,
    sendMessage: jest.fn(),
    stopBuilding: jest.fn(),
  };
  const voiceNodes = [
    { id: "VoiceInput-1", data: { type: "VoiceInput" } },
    { id: "VoiceOutput-1", data: { type: "VoiceOutput" } },
  ] as unknown as AllNodeType[];

  beforeEach(() => {
    act(() => {
      useFlowStore.setState({ nodes: voiceNodes });
      useVoiceClipStore.setState({ runPhase: "idle", replies: {} });
    });
  });

  it("says what the voice run is doing while it runs, and hides the old reply", () => {
    act(() =>
      useVoiceClipStore.setState({
        runPhase: "answering",
        replies: { "VoiceOutput-1": "data:audio/webm;base64,AA==" },
      }),
    );
    render(<NoInputView {...props} />);

    expect(screen.getByTestId("voice-run-phase")).toHaveTextContent(
      "The flow is answering…",
    );
    expect(screen.queryByTestId("voice-reply-player")).not.toBeInTheDocument();
  });

  it("shows the spoken reply once the run is done", () => {
    act(() =>
      useVoiceClipStore.setState({
        replies: { "VoiceOutput-1": "data:audio/webm;base64,AA==" },
      }),
    );
    render(<NoInputView {...props} />);

    expect(screen.queryByTestId("voice-run-phase")).not.toBeInTheDocument();
    expect(screen.getByTestId("voice-reply-player")).toBeInTheDocument();
  });
});
