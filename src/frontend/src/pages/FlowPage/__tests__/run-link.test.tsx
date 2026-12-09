// jsdom has no Request, which a data router builds for each navigation it lets through.
import "whatwg-fetch";
import { act, render, screen } from "@testing-library/react";
import { useCallback } from "react";
import {
  type BlockerFunction,
  createMemoryRouter,
  RouterProvider,
  useBlocker,
  useSearchParams,
} from "react-router-dom";
import {
  changesOnlyPinnedRun,
  flowRunPath,
  RUN_SEARCH_PARAM,
  searchWithPinnedRun,
} from "../run-link";

const RUN_A = "11111111-1111-4111-8111-111111111111";
const RUN_B = "22222222-2222-4222-8222-222222222222";

const at = (pathname: string, search = "", hash = "") => ({
  pathname,
  search,
  hash,
});

describe("flowRunPath", () => {
  it("links to the flow page with the run pinned", () => {
    expect(flowRunPath("flow-1", RUN_A)).toBe(`/flow/flow-1?run=${RUN_A}`);
  });

  it("encodes the flow ID as one path segment", () => {
    expect(flowRunPath("a/b c", RUN_A)).toBe(`/flow/a%2Fb%20c?run=${RUN_A}`);
  });
});

describe("searchWithPinnedRun", () => {
  it("adds the run to an empty query", () => {
    expect(searchWithPinnedRun("", RUN_A)).toBe(`?run=${RUN_A}`);
  });

  it("replaces a pinned run and keeps every other parameter", () => {
    expect(searchWithPinnedRun(`?tab=x&run=${RUN_B}&y=2`, RUN_A)).toBe(
      `?tab=x&run=${RUN_A}&y=2`,
    );
  });
});

describe("changesOnlyPinnedRun", () => {
  it.each([
    ["pins a run", at("/flow/f"), at("/flow/f", `?run=${RUN_A}`)],
    [
      "moves to another run",
      at("/flow/f", `?run=${RUN_A}`),
      at("/flow/f", `?run=${RUN_B}`),
    ],
    ["clears the pin", at("/flow/f", `?run=${RUN_A}`), at("/flow/f")],
    [
      "keeps other parameters in another order",
      at("/flow/f", "?a=1&b=2"),
      at("/flow/f", `?b=2&run=${RUN_A}&a=1`),
    ],
  ])("is true when the navigation %s", (_name, current, next) => {
    expect(changesOnlyPinnedRun(current, next)).toBe(true);
  });

  it.each([
    ["goes to another flow", at("/flow/f"), at("/flow/g", `?run=${RUN_A}`)],
    [
      "leaves the folder route",
      at("/flow/f/folder/p"),
      at("/flow/f", `?run=${RUN_A}`),
    ],
    [
      "also changes another parameter",
      at("/flow/f", "?version=v1"),
      at("/flow/f", `?run=${RUN_A}`),
    ],
    ["changes the hash", at("/flow/f"), at("/flow/f", `?run=${RUN_A}`, "#x")],
    [
      "changes nothing",
      at("/flow/f", `?run=${RUN_A}`),
      at("/flow/f", `?run=${RUN_A}`),
    ],
  ])("is false when the navigation %s", (_name, current, next) => {
    expect(changesOnlyPinnedRun(current, next)).toBe(false);
  });
});

/** The flow page's guard, as it is wired there, with unsaved changes. */
function GuardedCanvas() {
  const [params, setParams] = useSearchParams();
  const shouldBlock = useCallback<BlockerFunction>(
    ({ currentLocation, nextLocation }) =>
      !changesOnlyPinnedRun(currentLocation, nextLocation),
    [],
  );
  const blocker = useBlocker(shouldBlock);
  return (
    <>
      <p data-testid="pinned">{params.get(RUN_SEARCH_PARAM) ?? "none"}</p>
      <p data-testid="blocker">{blocker.state}</p>
      <button
        type="button"
        onClick={() =>
          setParams(
            (previous) => {
              const next = new URLSearchParams(previous);
              next.set(RUN_SEARCH_PARAM, RUN_A);
              return next;
            },
            { replace: true },
          )
        }
      >
        pin
      </button>
    </>
  );
}

function renderGuardedCanvas() {
  const router = createMemoryRouter(
    [
      { path: "/flow/:id", element: <GuardedCanvas /> },
      { path: "/all", element: <p>Flows</p> },
    ],
    { initialEntries: ["/flow/f"] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

describe("the flow page's unsaved-changes guard", () => {
  it("lets pinning a run through", async () => {
    const router = renderGuardedCanvas();

    await act(async () => screen.getByRole("button", { name: "pin" }).click());

    expect(screen.getByTestId("pinned")).toHaveTextContent(RUN_A);
    expect(screen.getByTestId("blocker")).toHaveTextContent("unblocked");
    expect(router.state.location.search).toBe(`?run=${RUN_A}`);
  });

  it("lets a run link to the open flow through", async () => {
    const router = renderGuardedCanvas();

    await act(() => router.navigate({ search: `?run=${RUN_B}` }));

    expect(screen.getByTestId("pinned")).toHaveTextContent(RUN_B);
    expect(screen.getByTestId("blocker")).toHaveTextContent("unblocked");
  });

  it("still stops leaving the flow", async () => {
    const router = renderGuardedCanvas();

    await act(() => router.navigate("/all"));

    expect(screen.getByTestId("blocker")).toHaveTextContent("blocked");
    expect(router.state.location.pathname).toBe("/flow/f");
  });
});
