import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import type { PlaygroundArtifactInfo } from "@/components/core/chatComponents/artifact/playground-artifact.types";
import type { ArtifactRow } from "../../artifacts-page.types";
import { ArtifactsTable } from "../artifacts-table";

jest.mock(
  "@/components/common/genericIconComponent",
  () =>
    function MockIcon({ name }: { name: string }) {
      return <span data-testid={`icon-${name}`} />;
    },
);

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

const row = (overrides: Partial<ArtifactRow> = {}): ArtifactRow => ({
  artifact: artifact(),
  flow: { state: "resolved", flowId: "flow-1", name: "Sales pipeline" },
  ...overrides,
});

const onOpen = jest.fn();
const onRename = jest.fn();
const onDelete = jest.fn();

const renderTable = (rows: ArtifactRow[] = [row()]) =>
  render(
    <MemoryRouter>
      <ArtifactsTable
        rows={rows}
        onOpen={onOpen}
        onRename={onRename}
        onDelete={onDelete}
      />
    </MemoryRouter>,
  );

describe("ArtifactsTable", () => {
  beforeEach(() => jest.clearAllMocks());

  it("shows the title, kind, flow and version count of a row", () => {
    renderTable();

    expect(screen.getByText("Sales report")).toBeInTheDocument();
    expect(screen.getByText("HTML page")).toBeInTheDocument();
    expect(screen.getByTestId("artifact-flow-link")).toHaveTextContent(
      "Sales pipeline",
    );
    expect(screen.getByTestId("artifact-flow-link")).toHaveAttribute(
      "href",
      "/flow/flow-1",
    );
    expect(screen.getByRole("cell", { name: "3" })).toBeInTheDocument();
  });

  it("keeps the table semantics a screen reader needs", () => {
    renderTable();

    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(
      screen.getByRole("columnheader", { name: "Title" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("columnheader", { name: "Flow" }),
    ).toBeInTheDocument();
    // Icon-only column: no visible label, but not a nameless columnheader.
    expect(
      screen.getByRole("columnheader", { name: "Artifact actions" }),
    ).toBeInTheDocument();
    expect(screen.getByTestId("artifact-actions-art-1")).toHaveAttribute(
      "aria-label",
      "Actions for Sales report",
    );
  });

  it("opens the artifact when its row is activated", async () => {
    const user = userEvent.setup();
    const only = row();
    renderTable([only]);

    await user.click(screen.getByTestId("artifact-open-art-1"));

    expect(onOpen).toHaveBeenCalledWith(only.artifact);
  });

  it("reaches rename and delete from the row menu", async () => {
    const user = userEvent.setup();
    const only = row();
    renderTable([only]);

    await user.click(screen.getByTestId("artifact-actions-art-1"));
    await user.click(screen.getByText("Rename"));
    expect(onRename).toHaveBeenCalledWith(only.artifact);

    await user.click(screen.getByTestId("artifact-actions-art-1"));
    await user.click(screen.getByText("Delete"));
    expect(onDelete).toHaveBeenCalledWith(only.artifact);
  });

  it("says the flow is unavailable when flow_id is null, with no link", () => {
    renderTable([
      row({
        artifact: artifact({ flow_id: null }),
        flow: { state: "deleted" },
      }),
    ]);

    const cell = screen.getByTestId("artifact-flow-unavailable");
    expect(cell).toHaveTextContent("Flow unavailable");
    expect(screen.queryByTestId("artifact-flow-link")).not.toBeInTheDocument();
    // Nothing to point at, so nothing to click: a deleted flow is not a dead link.
    expect(cell.getAttribute("title")).toBeNull();
  });

  it("gives a dangling flow_id the same treatment, with the id in the tooltip", () => {
    renderTable([
      row({
        artifact: artifact({ flow_id: "flow-404" }),
        flow: { state: "unresolved", flowId: "flow-404" },
      }),
    ]);

    const cell = screen.getByTestId("artifact-flow-unavailable");
    expect(cell).toHaveTextContent("Flow unavailable");
    expect(screen.queryByTestId("artifact-flow-link")).not.toBeInTheDocument();
    expect(cell).toHaveAttribute(
      "title",
      "No flow found for id flow-404. It may be deleted, or outside the projects you can see.",
    );
  });

  it("waits instead of claiming anything while the flow list loads", () => {
    renderTable([row({ flow: { state: "pending" } })]);

    expect(screen.getByTestId("artifact-flow-pending")).toBeInTheDocument();
    expect(
      screen.queryByTestId("artifact-flow-unavailable"),
    ).not.toBeInTheDocument();
  });

  it("truncates a long unbroken title inside its cell and keeps it in the tooltip", () => {
    const longTitle = `report-${"x".repeat(300)}`;
    renderTable([row({ artifact: artifact({ title: longTitle }) })]);

    const title = screen.getByTitle(longTitle);
    expect(title).toHaveClass("truncate");
    expect(title).toHaveClass("min-w-0");
    // The row button is the flex parent: without min-w-0 the title would push
    // the column past the table instead of truncating.
    expect(screen.getByTestId("artifact-open-art-1")).toHaveClass("min-w-0");
  });

  it("truncates a long unbroken flow name the same way", () => {
    const longName = `flow-${"y".repeat(300)}`;
    renderTable([
      row({ flow: { state: "resolved", flowId: "flow-1", name: longName } }),
    ]);

    const link = screen.getByTestId("artifact-flow-link");
    expect(link).toHaveClass("truncate");
    expect(link).toHaveClass("min-w-0");
    expect(link).toHaveAttribute("title", longName);
  });

  it("keeps the table scrollable at narrow widths instead of crushing the columns", () => {
    renderTable();

    expect(screen.getByTestId("artifacts-table-scroll")).toHaveClass(
      "overflow-x-auto",
    );
    expect(screen.getByRole("table").className).toMatch(/min-w-/);
  });

  it("renders one row per artifact for a full page", () => {
    const rows = Array.from({ length: 50 }, (_, index) =>
      row({
        artifact: artifact({ id: `art-${index}`, title: `Artifact ${index}` }),
      }),
    );

    renderTable(rows);

    expect(screen.getAllByRole("row")).toHaveLength(51); // 50 + header
    expect(screen.getByTestId("artifact-row-art-49")).toBeInTheDocument();
  });

  it("renders a header and no rows when the page is empty", () => {
    renderTable([]);

    expect(screen.getAllByRole("row")).toHaveLength(1);
  });
});
