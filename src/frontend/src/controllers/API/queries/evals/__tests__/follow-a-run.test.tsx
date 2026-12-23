// The two polls of an evaluation's page, with the page's hooks and retry rules. Only the server is made up.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { api } from "@/controllers/API/api";
import { useGetEvaluationRun, useGetEvaluationRuns } from "../use-evaluations";

jest.mock("@/controllers/API/api", () => ({ api: { get: jest.fn() } }));
const get = api.get as jest.Mock;

const httpError = (status: number) => ({
  isAxiosError: true,
  response: { status, headers: {} },
});
const NO_ANSWER = { isAxiosError: true, request: {} };

const comparisonRun = (index: number, status: string) => ({
  id: `run-${index}`,
  status,
  finished_at: status === "completed" ? new Date().toISOString() : null,
  config: { comparison: { id: "c", index, variants: [[], []] } },
});
let runs: ReturnType<typeof comparisonRun>[];
let failure: object | null;

beforeEach(() => {
  jest.useFakeTimers();
  failure = null;
  get.mockReset().mockImplementation(async (url: string) => {
    if (failure) throw failure;
    return { data: url.endsWith("/runs") ? { items: [...runs] } : runs[0] };
  });
});
afterEach(() => jest.useRealTimers());

const advance = (seconds: number) =>
  act(() => jest.advanceTimersByTimeAsync(seconds * 1000));

function follow<T>(hook: () => T) {
  const client = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(hook, { wrapper }).result;
}

const useRun = () => useGetEvaluationRun({ runId: "run-0" }).data?.status;
const useRuns = () =>
  useGetEvaluationRuns({ evaluationId: "e", comparisonId: "c", poll: true })
    .data?.items;

describe.each([
  ["the open run", useRun],
  ["the runs of a comparison", () => useRuns()?.[0].status],
])("%s", (_what, useStatus) => {
  beforeEach(() => {
    runs = [comparisonRun(1, "running")];
  });

  it.each([
    ["one refused request (429)", httpError(429), 6],
    ["a minute without a server", NO_ANSWER, 60],
  ])(
    "should show the end of the run after %s",
    async (_what, error, seconds) => {
      const status = follow(useStatus);
      await advance(1);
      expect(status.current).toBe("running");
      failure = error;
      await advance(seconds);
      failure = null;
      runs = [comparisonRun(1, "completed")];
      await advance(60);
      expect(status.current).toBe("completed");
    },
  );

  it("should not ask again once the run is deleted", async () => {
    follow(useStatus);
    await advance(1);
    failure = httpError(404);
    await advance(6);
    const asked = get.mock.calls.length;
    await advance(120);
    expect(get).toHaveBeenCalledTimes(asked);
  });
});

it("should show the next run of a comparison that started while the server was away", async () => {
  runs = [comparisonRun(0, "completed")];
  const shown = follow(useRuns);
  await advance(1);
  failure = NO_ANSWER;
  await advance(90);
  failure = null;
  runs = [...runs, comparisonRun(1, "running")];
  await advance(60);
  expect(shown.current).toHaveLength(2);
});

it("should load the runs after the first request failed", async () => {
  runs = [comparisonRun(1, "running")];
  failure = httpError(429);
  const shown = follow(useRuns);
  await advance(1);
  failure = null;
  await advance(15);
  expect(shown.current).toHaveLength(1);
});
