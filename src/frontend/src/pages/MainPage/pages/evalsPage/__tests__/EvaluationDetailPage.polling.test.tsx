// An evaluation's page keeps up with its runs while requests fail. Only the server is made up.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { SidebarProvider } from "@/components/ui/sidebar";
import { api } from "@/controllers/API/api";
import type { EvaluationRun } from "@/controllers/API/queries/evals/types";
import { useHealthCheck } from "@/pages/AppWrapperPage/hooks/use-health-check";
import { useUtilityStore } from "@/stores/utilityStore";
import EvaluationDetailPage from "../EvaluationDetailPage";
import { variantRun } from "./comparisonFixtures";

jest.mock("@/controllers/API/api", () => ({ api: { get: jest.fn() } }));
const get = api.get as jest.Mock;

const httpError = (status: number) => ({
  isAxiosError: true,
  response: { status },
});
const NO_ANSWER = { isAxiosError: true, request: {} };

const comparisonRun = (index: number, status: EvaluationRun["status"]) =>
  variantRun({ index, status, finishedAt: new Date().toISOString() });
let runs: EvaluationRun[];
let failure: object | null;

beforeEach(() => {
  jest.useFakeTimers();
  failure = null;
  get.mockReset().mockImplementation(async (url: string) => {
    // The page asks for the evaluation only once, when it opens. What fails here are the requests after that.
    if (url.endsWith("/evaluations/e")) return { data: { id: "e", name: "E" } };
    if (failure) throw failure;
    if (url.includes("health")) return { data: { status: "ok" } };
    return { data: url.endsWith("/runs") ? { items: runs } : runs[0] };
  });
});
afterEach(() => jest.useRealTimers());

const advance = (seconds: number) =>
  act(() => jest.advanceTimersByTimeAsync(seconds * 1000));

function PageWithHealthCheck() {
  useHealthCheck();
  return <EvaluationDetailPage />;
}
const openPage = (view = "runs", page = <EvaluationDetailPage />) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SidebarProvider>
        <MemoryRouter initialEntries={[`/evaluations/e?view=${view}`]}>
          <Routes>
            <Route path="/evaluations/:evaluationId" element={page} />
          </Routes>
        </MemoryRouter>
      </SidebarProvider>
    </QueryClientProvider>,
  );

it.each([
  ["one refused request (429)", httpError(429), 6],
  ["a minute without a server", NO_ANSWER, 60],
])("should show the end of the run after %s", async (_what, error, seconds) => {
  runs = [comparisonRun(1, "running")];
  openPage();
  await advance(1);
  expect(screen.getByTestId("run-status-running")).toBeInTheDocument();
  failure = error;
  await advance(seconds);
  failure = null;
  runs = [comparisonRun(1, "completed")];
  await advance(60);
  expect(screen.getByTestId("run-status-completed")).toBeInTheDocument();
  expect(screen.queryByTestId("cancel-run-button")).not.toBeInTheDocument();
});

it("should not ask again once the run is deleted", async () => {
  runs = [comparisonRun(1, "running")];
  openPage();
  await advance(1);
  failure = httpError(404);
  await advance(6);
  const asked = get.mock.calls.length;
  await advance(120);
  expect(get).toHaveBeenCalledTimes(asked);
});

it("should show the next run of a comparison that started while the server was away", async () => {
  runs = [comparisonRun(0, "completed")];
  openPage("comparison");
  await advance(1);
  failure = NO_ANSWER;
  await advance(90);
  failure = null;
  runs = [...runs, comparisonRun(1, "running")];
  await advance(60);
  expect(screen.getByTestId("run-status-running")).toBeInTheDocument();
});

it("should say that the runs could not load until they do", async () => {
  runs = [comparisonRun(1, "running")];
  failure = httpError(429);
  openPage();
  await advance(1);
  // The next requests get no answer, and each one is retried for half a minute.
  failure = NO_ANSWER;
  for (let second = 0; second < 90; second++) {
    expect(screen.getByTestId("evaluation-runs-load-error")).toBeVisible();
    await advance(1);
  }
  failure = null;
  await advance(60);
  expect(screen.getByTestId("run-row")).toBeInTheDocument();
});

it("should not hold back the app's dialog about a server that is away", async () => {
  const dialog = () => useUtilityStore.getState().healthCheckTimeout;
  runs = [comparisonRun(1, "running")];
  openPage("runs", <PageWithHealthCheck />);
  await advance(30);
  expect(dialog()).toBeNull();
  failure = NO_ANSWER;
  await advance(90);
  expect(dialog()).toBe("serverDown");
});

it("should not check on a server that is still working on an answer", async () => {
  runs = [comparisonRun(1, "running")];
  openPage("runs", <PageWithHealthCheck />);
  await advance(1);
  get.mockReset().mockReturnValue(new Promise(() => {}));
  await advance(60);
  expect(get).toHaveBeenCalled();
  expect(get).not.toHaveBeenCalledWith(expect.stringContaining("health"));
});
