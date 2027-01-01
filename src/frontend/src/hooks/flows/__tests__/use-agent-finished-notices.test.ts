import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { createElement, type ReactNode } from "react";

const apiGetMock = jest.fn();
const setSuccessDataMock = jest.fn();

jest.mock("@/controllers/API/api", () => ({
  api: { get: (...args: unknown[]) => apiGetMock(...args) },
}));

jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: (key: string) => `http://localhost/api/v1/${key.toLowerCase()}`,
}));

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (
    selector: (state: { setSuccessData: typeof setSuccessDataMock }) => unknown,
  ) => selector({ setSuccessData: setSuccessDataMock }),
}));

jest.mock("@/i18n", () => ({
  __esModule: true,
  default: {
    t: (key: string, options?: { name?: string }) =>
      options?.name ? `${key}:${options.name}` : key,
  },
}));

import { useAgentFinishedNotices } from "../use-agent-finished-notices";

const URL = "http://localhost/api/v1/flows/events/finished";

type Finished = { id: string; name: string | null; finished_at: number };
const reply = (now: number, flows: Finished[] = []) => ({
  data: { flows, now },
});

function mount() {
  const queryClient = new QueryClient();
  const invalidate = jest.spyOn(queryClient, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: queryClient }, children);
  const hook = renderHook(() => useAgentFinishedNotices(), { wrapper });
  return { hook, invalidate };
}

async function nextPoll() {
  await act(async () => {
    jest.advanceTimersByTime(5000);
  });
}

describe("useAgentFinishedNotices", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.useFakeTimers();
    window.history.pushState({}, "", "/flows");
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      value: "visible",
    });
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("starts from the server time, so older work is not announced", async () => {
    apiGetMock.mockResolvedValueOnce(reply(100));
    mount();
    await act(async () => {});

    expect(apiGetMock).toHaveBeenCalledWith(URL, { params: {} });
    expect(setSuccessDataMock).not.toHaveBeenCalled();
  });

  it("announces a flow the agent finished and asks from where it left off", async () => {
    apiGetMock
      .mockResolvedValueOnce(reply(100))
      .mockResolvedValueOnce(
        reply(105, [{ id: "f1", name: "Chat Flow", finished_at: 103 }]),
      );
    mount();
    await act(async () => {});
    await nextPoll();

    expect(apiGetMock).toHaveBeenLastCalledWith(URL, {
      params: { since: 100 },
    });
    expect(setSuccessDataMock).toHaveBeenCalledWith({
      title: "agentActivity.finishedOn:Chat Flow",
    });
  });

  it("announces each flow the agent finished by name", async () => {
    apiGetMock.mockResolvedValueOnce(reply(100)).mockResolvedValueOnce(
      reply(105, [
        { id: "f1", name: "Chat Flow", finished_at: 101 },
        { id: "f2", name: "RAG", finished_at: 102 },
      ]),
    );
    mount();
    await act(async () => {});
    await nextPoll();

    expect(setSuccessDataMock.mock.calls).toEqual([
      [{ title: "agentActivity.finishedOn:Chat Flow" }],
      [{ title: "agentActivity.finishedOn:RAG" }],
    ]);
  });

  it("uses the plain notice when the flow name is unknown", async () => {
    apiGetMock
      .mockResolvedValueOnce(reply(100))
      .mockResolvedValueOnce(
        reply(105, [{ id: "f1", name: null, finished_at: 103 }]),
      );
    mount();
    await act(async () => {});
    await nextPoll();

    expect(setSuccessDataMock).toHaveBeenCalledWith({
      title: "agentActivity.finished",
    });
  });

  it("stays quiet about the flow open on screen, which shows its own summary", async () => {
    window.history.pushState({}, "", "/flow/f1");
    apiGetMock
      .mockResolvedValueOnce(reply(100))
      .mockResolvedValueOnce(
        reply(105, [{ id: "f1", name: "Chat Flow", finished_at: 103 }]),
      );
    mount();
    await act(async () => {});
    await nextPoll();

    expect(setSuccessDataMock).not.toHaveBeenCalled();
  });

  it("refreshes the flow list so a flow the agent made shows up", async () => {
    apiGetMock
      .mockResolvedValueOnce(reply(100))
      .mockResolvedValueOnce(
        reply(105, [{ id: "f1", name: "Chat Flow", finished_at: 103 }]),
      );
    const { invalidate } = mount();
    await act(async () => {});
    await nextPoll();

    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["useGetFolder"] });
  });

  it("announces an end once when the server sends it again", async () => {
    const done = { id: "f1", name: "Chat Flow", finished_at: 103 };
    apiGetMock
      .mockResolvedValueOnce(reply(100))
      .mockResolvedValueOnce(reply(105, [done]))
      .mockResolvedValueOnce(reply(110, [done]));
    const { invalidate } = mount();
    await act(async () => {});
    await nextPoll();
    await nextPoll();

    expect(setSuccessDataMock).toHaveBeenCalledTimes(1);
    expect(invalidate).toHaveBeenCalledTimes(1);
  });

  it("does not ask while the tab is hidden", async () => {
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      value: "hidden",
    });
    mount();
    await act(async () => {});
    await nextPoll();

    expect(apiGetMock).not.toHaveBeenCalled();
  });

  it("keeps asking after a failed request", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    apiGetMock
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce(reply(100));
    mount();
    await act(async () => {});
    await nextPoll();

    expect(apiGetMock).toHaveBeenCalledTimes(2);
    warn.mockRestore();
  });

  it("stops asking once the app leaves the signed-in pages", async () => {
    apiGetMock.mockResolvedValue(reply(100));
    const { hook } = mount();
    await act(async () => {});
    hook.unmount();
    await nextPoll();

    expect(apiGetMock).toHaveBeenCalledTimes(1);
  });
});
