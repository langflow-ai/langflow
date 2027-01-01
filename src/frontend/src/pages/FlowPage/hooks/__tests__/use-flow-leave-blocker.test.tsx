// jsdom has no Request, which a data router builds for each navigation it lets through.
import "whatwg-fetch";
import { act, render, screen } from "@testing-library/react";
import {
  createMemoryRouter,
  RouterProvider,
  useSearchParams,
} from "react-router-dom";
import { RUN_SEARCH_PARAM } from "../../run-link";
import { useFlowLeaveBlocker } from "../use-flow-leave-blocker";

const RUN_A = "11111111-1111-4111-8111-111111111111";
const RUN_B = "22222222-2222-4222-8222-222222222222";

/** A canvas with the flow page's guard. */
function GuardedCanvas({ guardLeaving }: { guardLeaving: boolean }) {
  const [params, setParams] = useSearchParams();
  const blocker = useFlowLeaveBlocker(guardLeaving);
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

function renderGuardedCanvas(guardLeaving: boolean) {
  const router = createMemoryRouter(
    [
      {
        path: "/flow/:id",
        element: <GuardedCanvas guardLeaving={guardLeaving} />,
      },
      { path: "/all", element: <p>Flows</p> },
    ],
    { initialEntries: ["/flow/f"] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

describe("useFlowLeaveBlocker with unsaved changes or a running build", () => {
  it("lets pinning a run through", async () => {
    const router = renderGuardedCanvas(true);

    await act(async () => screen.getByRole("button", { name: "pin" }).click());

    expect(screen.getByTestId("pinned")).toHaveTextContent(RUN_A);
    expect(screen.getByTestId("blocker")).toHaveTextContent("unblocked");
    expect(router.state.location.search).toBe(`?run=${RUN_A}`);
  });

  it("lets a run link to the open flow through", async () => {
    const router = renderGuardedCanvas(true);

    await act(() => router.navigate({ search: `?run=${RUN_B}` }));

    expect(screen.getByTestId("pinned")).toHaveTextContent(RUN_B);
    expect(screen.getByTestId("blocker")).toHaveTextContent("unblocked");
  });

  it("stops leaving the flow", async () => {
    const router = renderGuardedCanvas(true);

    await act(() => router.navigate("/all"));

    expect(screen.getByTestId("blocker")).toHaveTextContent("blocked");
    expect(router.state.location.pathname).toBe("/flow/f");
  });

  it("stops a change to another query parameter", async () => {
    const router = renderGuardedCanvas(true);

    await act(() => router.navigate({ search: `?version=v1&run=${RUN_A}` }));

    expect(screen.getByTestId("blocker")).toHaveTextContent("blocked");
    expect(router.state.location.search).toBe("");
  });
});

describe("useFlowLeaveBlocker with nothing to lose", () => {
  it("lets leaving the flow through", async () => {
    const router = renderGuardedCanvas(false);

    await act(() => router.navigate("/all"));

    expect(screen.getByText("Flows")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/all");
  });
});
