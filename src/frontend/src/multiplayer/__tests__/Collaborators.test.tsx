import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useGetFlowShares } from "@/controllers/API/queries/flows/use-get-flow-shares";
import { useIsMobile } from "@/hooks/use-mobile";
import useAuthStore from "@/stores/authStore";
import useFlowStore from "@/stores/flowStore";
import useMultiplayerStore from "@/stores/multiplayerStore";
import type { FlowActivitySnapshot } from "../activity";
import Collaborators from "../components/Collaborators";

jest.mock("@/controllers/API/queries/flows/use-get-flow-shares");
jest.mock("@/hooks/use-mobile");
jest.mock("@/stores/authStore", () => ({
  __esModule: true,
  default: jest.fn(),
}));
jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: jest.fn(),
}));
jest.mock("@/stores/multiplayerStore", () => ({
  __esModule: true,
  default: jest.fn(),
}));

function setup(
  editorIds: string[],
  shareIds: string[],
  isMobile = false,
  viewerId?: string,
) {
  (useAuthStore as jest.Mock).mockImplementation((select) =>
    select({
      userData: viewerId ? { id: viewerId, username: viewerId } : null,
    }),
  );
  const activity: FlowActivitySnapshot = {
    flowId: "flow",
    editors: editorIds.map((id) => ({
      id,
      username: id,
      expiresAt: Date.now() + 30_000,
    })),
    nodes: new Map(),
    fields: new Map(),
    edges: new Map(),
  };
  (useFlowStore as jest.Mock).mockImplementation((select) =>
    select({ currentFlow: { id: "flow", user_id: "owner" } }),
  );
  (useMultiplayerStore as jest.Mock).mockImplementation((select) =>
    select({ activity }),
  );
  jest.mocked(useIsMobile).mockReturnValue(isMobile);
  jest.mocked(useGetFlowShares).mockReturnValue({
    isError: false,
    data: shareIds.map((id) => ({
      id: `share-${id}`,
      scope: "user",
      target_id: id,
      target_name: id,
    })),
  } as ReturnType<typeof useGetFlowShares>);
}

it("prioritizes recent editors, then shows only the remaining people in overflow", async () => {
  setup(["recent", "earlier"], ["alice", "bob", "earlier", "recent"]);
  const user = userEvent.setup();
  render(<Collaborators />);

  const row = screen.getByRole("list", { name: "Collaborators" });
  expect(
    within(row)
      .getAllByRole("img")
      .map((avatar) => avatar.getAttribute("aria-label")),
  ).toEqual(["recent (Active)", "earlier (Active)", "alice (Inactive)"]);
  expect(useGetFlowShares).toHaveBeenCalledWith("flow");

  await user.click(screen.getByRole("button", { name: "More collaborators" }));
  const overflow = screen.getByRole("dialog", { name: "More collaborators" });
  expect(within(overflow).getByText("bob")).toBeVisible();
  expect(within(overflow).getByText("Inactive")).toBeVisible();
  expect(within(overflow).queryByText("alice")).not.toBeInTheDocument();
  expect(within(overflow).queryByText("earlier")).not.toBeInTheDocument();
});

it("shows two avatars on small screens and hides overflow when everyone fits", () => {
  setup([], ["alice", "bob", "cris"], true);
  const { rerender } = render(<Collaborators />);

  expect(screen.getAllByRole("img")).toHaveLength(2);
  expect(
    screen.getByRole("button", { name: "More collaborators" }),
  ).toBeVisible();

  setup([], ["alice", "bob"]);
  rerender(<Collaborators />);

  expect(screen.getAllByRole("img")).toHaveLength(2);
  expect(
    screen.queryByRole("button", { name: "More collaborators" }),
  ).not.toBeInTheDocument();
});

it("keeps the viewer active after their last edit expires", () => {
  setup(["recent", "viewer"], ["viewer", "alice"], true, "viewer");
  const { rerender } = render(<Collaborators />);

  expect(
    screen
      .getAllByRole("img")
      .map((avatar) => avatar.getAttribute("aria-label")),
  ).toEqual(["viewer (Active)", "recent (Active)"]);

  setup([], ["alice"], true, "viewer");
  rerender(<Collaborators />);

  expect(screen.getByRole("img", { name: "viewer (Active)" })).toBeVisible();
  expect(screen.getByRole("img", { name: "alice (Inactive)" })).toBeVisible();
});
