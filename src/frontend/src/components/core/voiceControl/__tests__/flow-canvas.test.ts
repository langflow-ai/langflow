import useFlowStore from "@/stores/flowStore";
import { paintOpenFlow } from "../flow-canvas";

const get = jest.fn();
const mayRepaint = jest.fn();
const holdsEdit = jest.fn();

jest.mock("@/contexts", () => ({ queryClient: {} }));
jest.mock("@/controllers/API/api", () => ({
  api: { get: (...args: unknown[]) => get(...args) },
}));
jest.mock("@/hooks/flows/use-autosave-flow", () => ({ queueTail: jest.fn() }));
jest.mock("@/hooks/flows/agent-repaint-guard", () => ({
  mayRepaintAgentChange: () => mayRepaint(),
  holdsUnsavedEdit: () => holdsEdit(),
}));

const flow = { id: "a", name: "A", description: "", data: null };

describe("paintOpenFlow", () => {
  const apply = jest.fn();

  beforeEach(() => {
    jest.clearAllMocks();
    useFlowStore.setState({ onFlowPage: true, currentFlow: flow });
    get.mockResolvedValue({ data: flow });
    mayRepaint.mockResolvedValue(true);
    holdsEdit.mockReturnValue(false);
  });

  it("shows what the server saved", async () => {
    await expect(paintOpenFlow("a", apply)).resolves.toBe(true);
    expect(apply).toHaveBeenCalledTimes(1);
  });

  it("keeps an edit the person made while the assistant worked", async () => {
    mayRepaint.mockResolvedValue(false);
    await expect(paintOpenFlow("a", apply)).resolves.toBe(false);
    expect(apply).not.toHaveBeenCalled();
  });

  it("keeps an edit the person made while the new version loaded", async () => {
    mayRepaint.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
    holdsEdit.mockReturnValue(true);
    await expect(paintOpenFlow("a", apply)).resolves.toBe(false);
    expect(apply).not.toHaveBeenCalled();
  });
});
