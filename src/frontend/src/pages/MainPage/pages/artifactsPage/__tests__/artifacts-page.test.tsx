import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import type {
  PlaygroundArtifactInfo,
  PlaygroundArtifactList,
} from "@/components/core/chatComponents/artifact/playground-artifact.types";
import { SidebarProvider } from "@/components/ui/sidebar";
import { usePlaygroundStore } from "@/stores/playgroundStore";

interface ListQueryState {
  data: PlaygroundArtifactList | undefined;
  isLoading: boolean;
  isError: boolean;
}

let listState: ListQueryState;
let listParams: Record<string, unknown> | undefined;
let flowsData: { id: string; name: string }[] | undefined;
let isFlowsLoading: boolean;
const renameMutate = jest.fn();
const deleteMutate = jest.fn();

jest.mock("@/controllers/API/queries/artifacts", () => ({
  useGetPlaygroundArtifacts: (params: Record<string, unknown>) => {
    listParams = params;
    return listState;
  },
  usePatchPlaygroundArtifact: () => ({
    mutate: renameMutate,
    isPending: false,
  }),
  useDeletePlaygroundArtifact: () => ({
    mutate: deleteMutate,
    isPending: false,
  }),
}));

jest.mock(
  "@/controllers/API/queries/flows/use-get-refresh-flows-query",
  () => ({
    useGetRefreshFlowsQuery: () => ({
      data: flowsData,
      isLoading: isFlowsLoading,
    }),
  }),
);

jest.mock(
  "@/components/core/chatComponents/artifact/playground-artifact-panel",
  () => ({
    PlaygroundArtifactPanel: () => (
      <div data-testid="playground-artifact-panel" />
    ),
  }),
);

import { ArtifactsPage } from "../artifacts-page";

const artifact = (
  overrides: Partial<PlaygroundArtifactInfo> = {},
): PlaygroundArtifactInfo => ({
  id: "art-1",
  key: "sales-report",
  title: "Sales report",
  kind: "html",
  language: null,
  flow_id: "flow-1",
  latest_version: 3,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
  ...overrides,
});

const page = (
  artifacts: PlaygroundArtifactInfo[],
  overrides: Partial<PlaygroundArtifactList> = {},
): PlaygroundArtifactList => ({
  artifacts,
  total: artifacts.length,
  page: 1,
  limit: 20,
  total_pages: 1,
  ...overrides,
});

const LocationProbe = () => {
  const location = useLocation();
  return <output data-testid="location-search">{location.search}</output>;
};

const renderPage = (initialUrl = "/assets/artifacts") =>
  render(
    <MemoryRouter initialEntries={[initialUrl]}>
      <SidebarProvider>
        <ArtifactsPage />
        <LocationProbe />
      </SidebarProvider>
    </MemoryRouter>,
  );

describe("ArtifactsPage", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    listState = { data: page([artifact()]), isLoading: false, isError: false };
    listParams = undefined;
    flowsData = [{ id: "flow-1", name: "Sales pipeline" }];
    isFlowsLoading = false;
    act(() => usePlaygroundStore.getState().closeArtifact());
  });

  it("lists a page of artifacts with their flow", () => {
    listState.data = page([
      artifact(),
      artifact({ id: "art-2", title: "Revenue chart", kind: "code" }),
    ]);

    renderPage();

    expect(screen.getByText("Sales report")).toBeInTheDocument();
    expect(screen.getByText("Revenue chart")).toBeInTheDocument();
    expect(screen.getAllByTestId("artifact-flow-link")).toHaveLength(2);
    expect(screen.getAllByTestId("artifact-flow-link")[0]).toHaveTextContent(
      "Sales pipeline",
    );
    expect(screen.getByText("Code file")).toBeInTheDocument();
  });

  it("asks for the first page, newest first, by default", () => {
    renderPage();

    expect(listParams).toMatchObject({ limit: 20, offset: 0 });
    expect(listParams?.search).toBeUndefined();
    expect(listParams?.kind).toBeUndefined();
  });

  it("invites the user to make one when the account has none", () => {
    listState.data = page([]);

    renderPage();

    expect(screen.getByText("No artifacts yet")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("says a filter matched nothing rather than claiming there are none", () => {
    listState.data = page([]);

    renderPage("/assets/artifacts?search=nothing-here");

    expect(screen.getByText("No artifacts match")).toBeInTheDocument();
    expect(screen.queryByText("No artifacts yet")).not.toBeInTheDocument();
  });

  it("explains a failed load", () => {
    listState = { data: undefined, isLoading: false, isError: true };

    renderPage();

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Artifacts couldn't be loaded. Try again.",
    );
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("shows a loading state before the first page arrives", () => {
    listState = { data: undefined, isLoading: true, isError: false };

    renderPage();

    expect(screen.getByTestId("artifacts-loading")).toHaveAttribute(
      "aria-label",
      "Loading artifacts",
    );
  });

  it("turns the URL's search and kind into query params", () => {
    renderPage("/assets/artifacts?search=sales&kind=code");

    expect(listParams).toMatchObject({
      search: "sales",
      kind: "code",
      offset: 0,
    });
    expect(screen.getByTestId("artifacts-search-input")).toHaveValue("sales");
  });

  it("turns the URL's page into the matching offset", () => {
    listState.data = page([artifact()], { page: 3, total: 55, total_pages: 3 });

    renderPage("/assets/artifacts?page=3");

    expect(listParams).toMatchObject({ limit: 20, offset: 40 });
  });

  it("writes the search into the URL and the request once typing settles", async () => {
    jest.useFakeTimers();
    const user = userEvent.setup({
      advanceTimers: jest.advanceTimersByTime,
    });
    renderPage();

    await user.type(screen.getByTestId("artifacts-search-input"), "revenue");
    act(() => jest.advanceTimersByTime(300));

    expect(screen.getByTestId("location-search")).toHaveTextContent(
      "?search=revenue",
    );
    expect(listParams).toMatchObject({ search: "revenue", offset: 0 });
    jest.useRealTimers();
  });

  it("asks for the next page's offset when the paginator moves", async () => {
    const user = userEvent.setup();
    listState.data = page([artifact()], { total: 55, total_pages: 3 });

    renderPage();

    await user.click(screen.getByRole("button", { name: "Go to next page" }));

    expect(screen.getByTestId("location-search")).toHaveTextContent("?page=2");
    expect(listParams).toMatchObject({ offset: 20 });
  });

  it("corrects a page past the end instead of stranding the user on it", async () => {
    // 16 artifacts, 20 per page: ?page=2 is a page that cannot exist. It used
    // to render the account-is-empty invitation with no pager to get back.
    listState.data = page(
      Array.from({ length: 16 }, (_, index) =>
        artifact({ id: `art-${index}`, title: `Artifact ${index}` }),
      ),
      { page: 1, total: 16, total_pages: 1 },
    );

    renderPage("/assets/artifacts?page=2");

    await waitFor(() =>
      expect(screen.getByTestId("location-search")).toHaveTextContent(""),
    );
    expect(screen.queryByText("No artifacts yet")).not.toBeInTheDocument();
    expect(screen.queryByText("No artifacts match")).not.toBeInTheDocument();
    expect(listParams).toMatchObject({ offset: 0 });
    expect(screen.getByText("Artifact 0")).toBeInTheDocument();
  });

  it("corrects to the last real page, not to the first", async () => {
    listState.data = page([artifact()], { page: 1, total: 45, total_pages: 3 });

    renderPage("/assets/artifacts?page=9");

    await waitFor(() =>
      expect(screen.getByTestId("location-search")).toHaveTextContent(
        "?page=3",
      ),
    );
    expect(listParams).toMatchObject({ offset: 40 });
  });

  it("still says the account is empty when it really is, on any page", () => {
    listState.data = page([], { page: 1, total: 0, total_pages: 0 });

    renderPage("/assets/artifacts?page=4");

    expect(screen.getByText("No artifacts yet")).toBeInTheDocument();
  });

  it("does not call a filtered no-match an empty account", () => {
    listState.data = page([], { page: 1, total: 0, total_pages: 0 });

    renderPage("/assets/artifacts?kind=code");

    expect(screen.getByText("No artifacts match")).toBeInTheDocument();
    expect(screen.queryByText("No artifacts yet")).not.toBeInTheDocument();
  });

  it("hides the paginator when everything fits on one page", () => {
    renderPage();

    expect(
      screen.queryByRole("button", { name: "Go to next page" }),
    ).not.toBeInTheDocument();
  });

  it("opens the viewer on the artifact that was clicked", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(
      screen.queryByTestId("playground-artifact-panel"),
    ).not.toBeInTheDocument();

    await user.click(screen.getByTestId("artifact-open-art-1"));

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByTestId("playground-artifact-panel")).toBeInTheDocument();
    expect(usePlaygroundStore.getState().openArtifact).toMatchObject({
      artifact_id: "art-1",
      artifact_key: "sales-report",
      version: 3,
      kind: "html",
    });
  });

  it("asks before deleting, and leaves the artifact alone when cancelled", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByTestId("artifact-actions-art-1"));
    await user.click(screen.getByText("Delete"));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent(
      'This will permanently delete the artifact "Sales report" and every version of it.',
    );
    expect(deleteMutate).not.toHaveBeenCalled();

    await user.click(
      screen.getByTestId("btn_cancel_delete_confirmation_modal"),
    );

    expect(deleteMutate).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(screen.getByText("Sales report")).toBeInTheDocument();
  });

  it("deletes once the confirmation is given", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByTestId("artifact-actions-art-1"));
    await user.click(screen.getByText("Delete"));
    await user.click(
      screen.getByTestId("btn_delete_delete_confirmation_modal"),
    );

    expect(deleteMutate).toHaveBeenCalledWith(
      { artifactId: "art-1" },
      expect.anything(),
    );
  });

  it("wraps a long unbroken title in the delete confirmation", async () => {
    const user = userEvent.setup();
    const longTitle = `report-${"x".repeat(300)}`;
    listState.data = page([artifact({ title: longTitle })]);

    renderPage();

    await user.click(screen.getByTestId("artifact-actions-art-1"));
    await user.click(screen.getByText("Delete"));

    const body = within(screen.getByRole("dialog")).getByText(
      new RegExp(longTitle.slice(0, 40)),
    );
    expect(body.className).toContain("[overflow-wrap:anywhere]");
  });

  it("sends the new title as a PATCH and shows it once saved", async () => {
    const user = userEvent.setup();
    renameMutate.mockImplementation((_params, options) => {
      listState.data = page([artifact({ title: "Q3 sales report" })]);
      options?.onSuccess?.();
    });

    renderPage();

    await user.click(screen.getByTestId("artifact-actions-art-1"));
    await user.click(screen.getByText("Rename"));

    const input = screen.getByTestId("artifact-rename-input");
    expect(input).toHaveValue("Sales report");
    await user.clear(input);
    await user.type(input, "Q3 sales report");
    await user.click(screen.getByTestId("artifact-rename-submit"));

    expect(renameMutate).toHaveBeenCalledWith(
      { artifactId: "art-1", title: "Q3 sales report" },
      expect.anything(),
    );
    await waitFor(() =>
      expect(screen.getByText("Q3 sales report")).toBeInTheDocument(),
    );
  });

  it("refuses to send an empty title", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByTestId("artifact-actions-art-1"));
    await user.click(screen.getByText("Rename"));
    await user.clear(screen.getByTestId("artifact-rename-input"));

    expect(screen.getByTestId("artifact-rename-submit")).toBeDisabled();
    await user.click(screen.getByTestId("artifact-rename-submit"));
    expect(renameMutate).not.toHaveBeenCalled();
  });

  it("shows the deleted-flow treatment for an artifact whose flow is gone", () => {
    listState.data = page([artifact({ flow_id: null })]);

    renderPage();

    expect(screen.getByTestId("artifact-flow-unavailable")).toHaveTextContent(
      "Flow unavailable",
    );
    expect(screen.queryByTestId("artifact-flow-link")).not.toBeInTheDocument();
  });

  it("shows the same treatment for a flow_id no flow answers to", () => {
    listState.data = page([artifact({ flow_id: "flow-404" })]);

    renderPage();

    expect(screen.getByTestId("artifact-flow-unavailable")).toHaveTextContent(
      "Flow unavailable",
    );
    expect(screen.queryByTestId("artifact-flow-link")).not.toBeInTheDocument();
  });
});
