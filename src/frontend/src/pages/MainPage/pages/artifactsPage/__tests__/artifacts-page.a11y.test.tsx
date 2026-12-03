import { render } from "@testing-library/react";
import { axe } from "jest-axe";
import { MemoryRouter } from "react-router-dom";
import type {
  PlaygroundArtifactInfo,
  PlaygroundArtifactList,
} from "@/components/core/chatComponents/artifact/playground-artifact.types";
import { SidebarProvider } from "@/components/ui/sidebar";

interface ListQueryState {
  data: PlaygroundArtifactList | undefined;
  isLoading: boolean;
  isError: boolean;
}

let listState: ListQueryState;

jest.mock("@/controllers/API/queries/artifacts", () => ({
  useGetPlaygroundArtifacts: () => listState,
  usePatchPlaygroundArtifact: () => ({ mutate: jest.fn(), isPending: false }),
  useDeletePlaygroundArtifact: () => ({ mutate: jest.fn(), isPending: false }),
}));

jest.mock(
  "@/controllers/API/queries/flows/use-get-refresh-flows-query",
  () => ({
    useGetRefreshFlowsQuery: () => ({
      data: [{ id: "flow-1", name: "Sales pipeline" }],
      isLoading: false,
    }),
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

const page = (artifacts: PlaygroundArtifactInfo[]): PlaygroundArtifactList => ({
  artifacts,
  total: artifacts.length,
  page: 1,
  limit: 20,
  total_pages: 1,
});

/**
 * The gallery is registered in `scripts/a11y/a11y_routes.json`, whose scanner
 * runs axe against the live route. These runs are the same rule set in jsdom,
 * so a structural violation fails here first — before the Playwright scan, and
 * in every state the page can be in rather than only the seeded one.
 *
 * `<main>` stands in for the app shell's landmark, which the page renders
 * inside; without it the `region` rule fires on the shell's absence rather
 * than on anything this page does.
 */
const renderPage = () =>
  render(
    <MemoryRouter initialEntries={["/assets/artifacts"]}>
      <SidebarProvider>
        <main>
          <ArtifactsPage />
        </main>
      </SidebarProvider>
    </MemoryRouter>,
  );

describe("ArtifactsPage accessibility", () => {
  it("has no detectable axe violations with a page of artifacts", async () => {
    listState = {
      data: page([
        artifact(),
        artifact({ id: "art-2", title: "Revenue chart", kind: "code" }),
        artifact({ id: "art-3", title: "Orphan", flow_id: null }),
      ]),
      isLoading: false,
      isError: false,
    };

    const { container } = renderPage();

    expect(await axe(container)).toHaveNoViolations();
  });

  it("has no detectable axe violations while empty", async () => {
    listState = { data: page([]), isLoading: false, isError: false };

    const { container } = renderPage();

    expect(await axe(container)).toHaveNoViolations();
  });

  it("has no detectable axe violations in the error state", async () => {
    listState = { data: undefined, isLoading: false, isError: true };

    const { container } = renderPage();

    expect(await axe(container)).toHaveNoViolations();
  });

  it("has no detectable axe violations while loading", async () => {
    listState = { data: undefined, isLoading: true, isError: false };

    const { container } = renderPage();

    expect(await axe(container)).toHaveNoViolations();
  });

  it("gives the page a heading and the table a named actions column", () => {
    listState = { data: page([artifact()]), isLoading: false, isError: false };

    const { getByRole } = renderPage();

    expect(getByRole("table")).toBeInTheDocument();
    expect(
      getByRole("columnheader", { name: "Artifact actions" }),
    ).toBeInTheDocument();
  });
});
