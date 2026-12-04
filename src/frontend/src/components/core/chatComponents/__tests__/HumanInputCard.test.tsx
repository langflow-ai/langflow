import { act, fireEvent, render, screen } from "@testing-library/react";
import { markHumanInputSubmitted } from "@/controllers/API/agui/human-input-card";
import type { InteractiveContent } from "@/types/chat";
import HumanInputCard from "../HumanInputCard";

const mockResume = jest.fn();
let mockIsPending = false;
const mockConsume = jest.fn();
const mockSetAwaitingInput = jest.fn();
const mockSetIsBuilding = jest.fn();
const mockSetErrorData = jest.fn();

jest.mock("@/contexts", () => ({
  queryClient: { invalidateQueries: jest.fn() },
}));
jest.mock("@/controllers/API/queries/workflows/use-resume-workflow", () => ({
  useResumeWorkflow: () => ({ mutate: mockResume, isPending: mockIsPending }),
}));
jest.mock("@/controllers/API/agui/run-flow-bridge", () => ({
  consumeBackgroundEvents: (...args: unknown[]) => mockConsume(...args),
}));
jest.mock("@/controllers/API/agui/human-input-card", () => ({
  getResumeContext: () => ({ jobId: "job-1", opts: { flowId: "f1" } }),
  markHumanInputSubmitted: jest.fn(),
}));
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({
      setAwaitingInput: mockSetAwaitingInput,
      setIsBuilding: mockSetIsBuilding,
    }),
  },
}));
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (s: { setErrorData: unknown }) => unknown) =>
    selector({ setErrorData: mockSetErrorData }),
}));

jest.mock("../../../common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => (
    <span data-testid={`icon-${name}`} />
  ),
}));

// Resolve t() to the key so the header label can be asserted deterministically
// without initializing the i18n bundle.
jest.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children: string }) => <span>{children}</span>,
}));
jest.mock("remark-gfm", () => ({ __esModule: true, default: () => {} }));

jest.mock("@/components/ui/button", () => ({
  // biome-ignore lint/suspicious/noExplicitAny: jest mock forwards arbitrary props
  Button: ({ children, ...props }: any) => (
    <button {...props}>{children}</button>
  ),
}));
jest.mock("@/components/ui/input", () => ({
  // biome-ignore lint/suspicious/noExplicitAny: jest mock forwards arbitrary props
  Input: (props: any) => <input {...props} />,
}));

const _approval: InteractiveContent = {
  type: "human_input",
  kind: "tool_approval",
  request_id: "node:job-1",
  prompt: "Approve refund?",
  options: [
    { action_id: "approve", label: "Approve" },
    { action_id: "reject", label: "Reject" },
  ],
  allowed_decisions: ["approve", "reject"],
};

describe("HumanInputCard", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockIsPending = false;
  });

  it("renders the prompt and one button per option", () => {
    render(<HumanInputCard content={_approval} onSubmit={jest.fn()} />);
    expect(screen.getByText("Approve refund?")).toBeInTheDocument();
    expect(
      screen.getByTestId("human-input-decision-approve"),
    ).toBeInTheDocument();
    expect(
      screen.getByTestId("human-input-decision-reject"),
    ).toBeInTheDocument();
  });

  it("submits the chosen action with empty values when there are no form fields", () => {
    const onSubmit = jest.fn();
    render(<HumanInputCard content={_approval} onSubmit={onSubmit} />);
    fireEvent.click(screen.getByTestId("human-input-decision-approve"));
    expect(onSubmit).toHaveBeenCalledWith({ action_id: "approve", values: {} });
  });

  it("disables the controls once submitted", () => {
    const onSubmit = jest.fn();
    render(
      <HumanInputCard content={_approval} onSubmit={onSubmit} submitted />,
    );
    fireEvent.click(screen.getByTestId("human-input-decision-approve"));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByTestId("human-input-decision-approve")).toBeDisabled();
  });

  it("collects form field values into the decision (node_input)", () => {
    const onSubmit = jest.fn();
    const nodeInput: InteractiveContent = {
      type: "human_input",
      kind: "node_input",
      request_id: "node:job-2",
      prompt: "Pick one",
      options: [
        { action_id: "a", label: "A" },
        { action_id: "b", label: "B" },
        { action_id: "c", label: "C" },
      ],
      schema: [{ name: "reason", type: "str", required: true }],
      allowed_decisions: ["a", "b", "c"],
    };
    render(<HumanInputCard content={nodeInput} onSubmit={onSubmit} />);
    expect(screen.getAllByRole("button")).toHaveLength(3);
    fireEvent.change(screen.getByTestId("human-input-field-reason"), {
      target: { value: "fraud" },
    });
    fireEvent.click(screen.getByTestId("human-input-decision-b"));
    expect(onSubmit).toHaveBeenCalledWith({
      action_id: "b",
      values: { reason: "fraud" },
    });
  });

  it("renders closed when the pause was superseded by a new run", () => {
    const onSubmit = jest.fn();
    render(
      <HumanInputCard
        content={{ ..._approval, superseded: true }}
        onSubmit={onSubmit}
      />,
    );
    expect(screen.getByTestId("icon-CircleOff")).toBeInTheDocument();
    const approve = screen.getByTestId("human-input-decision-approve");
    expect(approve).toBeDisabled();
    fireEvent.click(approve);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("keeps an answered card rendered as answered even if flagged superseded", () => {
    render(
      <HumanInputCard
        content={{
          ..._approval,
          superseded: true,
          submitted_action: "approve",
        }}
      />,
    );
    expect(screen.queryByTestId("icon-CircleOff")).not.toBeInTheDocument();
    // An answered card shows the submitted header, not the waiting one.
    expect(screen.getByText("humanInput.submitted")).toBeInTheDocument();
    expect(
      screen.queryByText("humanInput.waitingForInput"),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("human-input-decision-approve")).toBeDisabled();
  });

  it("shows the submitted header only after the resume succeeds", () => {
    const content: InteractiveContent = { ..._approval, job_id: "job-1" };
    const { rerender } = render(<HumanInputCard content={content} />);
    // Before answering: the waiting header, not the submitted one.
    expect(screen.getByText("humanInput.waitingForInput")).toBeInTheDocument();
    expect(screen.queryByText("humanInput.submitted")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("human-input-decision-approve"));
    expect(screen.getByText("humanInput.waitingForInput")).toBeInTheDocument();
    expect(markHumanInputSubmitted).not.toHaveBeenCalled();

    const { onSuccess } = mockResume.mock.calls[0][1];
    act(() => onSuccess());
    expect(markHumanInputSubmitted).toHaveBeenCalledWith(
      content.request_id,
      "approve",
    );
    expect(screen.getByText("humanInput.submitted")).toBeInTheDocument();
    expect(
      screen.queryByText("humanInput.waitingForInput"),
    ).not.toBeInTheDocument();

    // And it stays answered after the stream reattach re-renders the card with
    // the server-stamped submitted_action (the message-list refetch on resume).
    rerender(
      <HumanInputCard content={{ ...content, submitted_action: "approve" }} />,
    );
    expect(screen.getByText("humanInput.submitted")).toBeInTheDocument();
    expect(
      screen.queryByText("humanInput.waitingForInput"),
    ).not.toBeInTheDocument();
  });

  it("resumes the run itself when no onSubmit is provided", () => {
    const content: InteractiveContent = { ..._approval, job_id: "job-1" };
    render(<HumanInputCard content={content} />);
    fireEvent.click(screen.getByTestId("human-input-decision-approve"));
    expect(mockResume).toHaveBeenCalledWith(
      {
        jobId: "job-1",
        requestId: "node:job-1",
        decision: { action_id: "approve", values: {} },
      },
      expect.objectContaining({ onSuccess: expect.any(Function) }),
    );
    const { onSuccess } = mockResume.mock.calls[0][1];
    act(() => onSuccess());
    expect(mockSetAwaitingInput).toHaveBeenCalledWith(false);
    expect(mockSetIsBuilding).toHaveBeenCalledWith(true);
    // Resume reattach is silent: a continuation is not a user-initiated build, so it must not
    // raise the "Flow built successfully" toast on the canvas.
    expect(mockConsume).toHaveBeenCalledWith(
      "job-1",
      { flowId: "f1", silent: true },
      undefined,
      {
        skipCardInjection: true,
      },
    );
  });

  it("disables decisions while the resume is pending", () => {
    const content: InteractiveContent = { ..._approval, job_id: "job-1" };
    const { rerender } = render(<HumanInputCard content={content} />);
    fireEvent.click(screen.getByTestId("human-input-decision-approve"));
    mockIsPending = true;
    rerender(<HumanInputCard content={content} />);
    expect(screen.getByTestId("human-input-decision-approve")).toBeDisabled();
    expect(screen.getByTestId("human-input-decision-reject")).toBeDisabled();
    expect(screen.queryByText("humanInput.submitted")).not.toBeInTheDocument();
  });

  it("keeps a failed decision out of the caches and allows a retry", () => {
    const content: InteractiveContent = { ..._approval, job_id: "job-1" };
    const { rerender } = render(<HumanInputCard content={content} />);
    const approve = screen.getByTestId("human-input-decision-approve");
    fireEvent.click(approve);
    mockIsPending = true;
    rerender(<HumanInputCard content={content} />);
    const { onError } = mockResume.mock.calls[0][1];
    act(() => onError(new Error("Connection lost")));
    mockIsPending = false;
    rerender(<HumanInputCard content={content} />);
    expect(markHumanInputSubmitted).not.toHaveBeenCalled();
    expect(screen.getByText("humanInput.waitingForInput")).toBeInTheDocument();
    expect(mockSetErrorData).toHaveBeenCalledWith({
      title: "humanInput.resumeFailed",
      list: ["Connection lost"],
    });
    expect(approve).toBeEnabled();
    fireEvent.click(approve);
    expect(mockResume).toHaveBeenCalledTimes(2);
  });

  it("renders resolved on reload when content carries submitted_action", () => {
    const content: InteractiveContent = {
      ..._approval,
      job_id: "job-1",
      submitted_action: "approve",
    };
    render(<HumanInputCard content={content} />);
    // Only the chosen option is shown; the others are gone; no resume is fired.
    expect(
      screen.getByTestId("human-input-decision-approve"),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId("human-input-decision-reject"),
    ).not.toBeInTheDocument();
    expect(mockResume).not.toHaveBeenCalled();
  });

  it("keeps only the confirmed option after the resume succeeds", () => {
    const content: InteractiveContent = { ..._approval, job_id: "job-1" };
    render(<HumanInputCard content={content} />);
    expect(
      screen.getByTestId("human-input-decision-reject"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("human-input-decision-approve"));
    const { onSuccess } = mockResume.mock.calls[0][1];
    act(() => onSuccess());
    expect(
      screen.getByTestId("human-input-decision-approve"),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId("human-input-decision-reject"),
    ).not.toBeInTheDocument();
  });
});
