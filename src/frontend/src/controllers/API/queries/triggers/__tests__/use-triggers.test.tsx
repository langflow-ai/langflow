import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { makeEvent } from "@/components/core/triggers/__tests__/fixtures";
import {
  getTriggerEvent,
  listTriggerEvents,
  listTriggerSessions,
  startTriggerCapture,
} from "../api";
import { triggersKeys } from "../keys";
import {
  TRIGGER_SESSIONS_BATCH_SIZE,
  useStartTriggerCaptureMutation,
  useTriggerEventQuery,
  useTriggerEventsQuery,
  useTriggerSessionsQuery,
} from "../use-triggers";

jest.mock("../api", () => ({
  getTriggerEvent: jest.fn(),
  listTriggerEvents: jest.fn(),
  listTriggerSessions: jest.fn(),
  startTriggerCapture: jest.fn(),
}));
jest.mock("@/stores/utilityStore", () => ({
  useUtilityStore: (selector: (state: unknown) => unknown) =>
    selector({ triggerPollingInterval: 0 }),
}));

const wrapper = (
  client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  }),
) => {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
};

beforeEach(() => jest.resetAllMocks());

it("loads more than 200 events using bounded offset pages", async () => {
  const events = Array.from({ length: 220 }, (_, id) =>
    makeEvent({ id: String(id) }),
  );
  jest
    .mocked(listTriggerEvents)
    .mockImplementation(async (_id, options = {}) =>
      events.slice(
        options.offset ?? 0,
        (options.offset ?? 0) + (options.limit ?? 50),
      ),
    );
  const { result } = renderHook(() => useTriggerEventsQuery("first"), {
    wrapper: wrapper(),
  });
  await waitFor(() => expect(result.current.data).toHaveLength(50));
  for (let page = 1; page <= 4; page++) {
    await act(async () => {
      await result.current.fetchNextPage();
    });
    await waitFor(() =>
      expect(result.current.data).toHaveLength(Math.min((page + 1) * 50, 220)),
    );
  }
  expect(result.current.data).toHaveLength(220);
  expect(result.current.hasNextPage).toBe(false);
  expect(listTriggerEvents).toHaveBeenLastCalledWith("first", {
    limit: 51,
    offset: 200,
  });
});

it("retains loaded rows while fetching older events and clears them for another trigger", async () => {
  let finish: (rows: ReturnType<typeof makeEvent>[]) => void = () => {};
  jest
    .mocked(listTriggerEvents)
    .mockResolvedValueOnce(
      Array.from({ length: 51 }, (_, id) => makeEvent({ id: String(id) })),
    )
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockImplementationOnce(() => new Promise(() => {}));
  const { result, rerender } = renderHook(
    ({ id }) => useTriggerEventsQuery(id),
    {
      initialProps: { id: "first" },
      wrapper: wrapper(),
    },
  );
  await waitFor(() => expect(result.current.data).toHaveLength(50));
  act(() => {
    void result.current.fetchNextPage();
  });
  await waitFor(() => expect(result.current.isFetchingNextPage).toBe(true));
  expect(result.current.data).toHaveLength(50);
  expect(result.current.hasNextPage).toBe(true);
  await act(async () => {
    finish([makeEvent({ id: "older" })]);
  });
  rerender({ id: "second" });
  expect(result.current.data).toBeUndefined();
});

it("pages a filter's matches apart from the unfiltered list", async () => {
  jest
    .mocked(listTriggerEvents)
    .mockImplementation(async (_id, options) =>
      options?.filter === "failed"
        ? [{ id: "older-failure" } as never]
        : [{ id: "newest" } as never],
    );
  const render = wrapper();

  const all = renderHook(() => useTriggerEventsQuery("t1"), {
    wrapper: render,
  });
  const failed = renderHook(
    () => useTriggerEventsQuery("t1", { filter: "failed" }),
    { wrapper: render },
  );

  await waitFor(() => expect(failed.result.current.data).toHaveLength(1));
  await waitFor(() => expect(all.result.current.data).toHaveLength(1));
  expect(failed.result.current.data?.[0].id).toBe("older-failure");
  expect(all.result.current.data?.[0].id).toBe("newest");
  expect(listTriggerEvents).toHaveBeenCalledWith("t1", {
    limit: 51,
    offset: 0,
    filter: "failed",
  });
});

it("labels sessions in batches, skipping ids no trigger made", async () => {
  jest
    .mocked(listTriggerSessions)
    .mockImplementation(async (_flowId, ids) =>
      ids.map((id) => ({ session_id: id }) as never),
    );
  const runs = Array.from(
    { length: 120 },
    (_, index) => `trigger:t1:e${index}`,
  );

  const { result } = renderHook(
    () => useTriggerSessionsQuery("f1", ["f1", "my chat", ...runs]),
    { wrapper: wrapper() },
  );

  await waitFor(() => expect(result.current.data).toHaveLength(120));
  expect(listTriggerSessions).toHaveBeenCalledTimes(
    Math.ceil(120 / TRIGGER_SESSIONS_BATCH_SIZE),
  );
  expect(listTriggerSessions).toHaveBeenCalledWith(
    "f1",
    runs.slice(0, TRIGGER_SESSIONS_BATCH_SIZE),
  );
});

it("notes a started capture before refreshing triggers", async () => {
  const client = new QueryClient();
  const order: string[] = [];
  const invalidate = jest
    .spyOn(client, "invalidateQueries")
    .mockImplementation(async () => {
      order.push("invalidate");
    });
  jest.mocked(startTriggerCapture).mockResolvedValue({ id: "cap-1" } as never);
  const { result } = renderHook(
    () =>
      useStartTriggerCaptureMutation({
        onStarted: (capture) => order.push(`started:${capture.id}`),
      }),
    { wrapper: wrapper(client) },
  );

  await act(async () => {
    await result.current.mutateAsync("t1");
  });

  expect(startTriggerCapture).toHaveBeenCalledWith("t1");
  expect(order).toEqual(["started:cap-1", "invalidate"]);
  expect(invalidate).toHaveBeenCalledWith({ queryKey: triggersKeys.all });
});

it("fetches one event only when asked", async () => {
  jest.mocked(getTriggerEvent).mockResolvedValue(makeEvent({ id: "e9" }));
  const { result, rerender } = renderHook(
    ({ enabled }) => useTriggerEventQuery("t1", "e9", enabled),
    { wrapper: wrapper(), initialProps: { enabled: false } },
  );

  expect(getTriggerEvent).not.toHaveBeenCalled();
  rerender({ enabled: true });
  await waitFor(() => expect(result.current.data?.id).toBe("e9"));
  expect(getTriggerEvent).toHaveBeenCalledWith("t1", "e9");
});
