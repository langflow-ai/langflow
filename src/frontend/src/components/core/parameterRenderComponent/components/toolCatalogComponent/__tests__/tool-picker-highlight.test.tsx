import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ToolPicker } from "../components/tool-picker";
import type { CatalogOption, CatalogOptionGroup } from "../tool-catalog.types";
import { toolComponent } from "./fixtures";

const option = (category: string, componentType: string, name: string) => ({
  componentType,
  category,
  component: toolComponent(name, { description: "" }),
  isWired: false,
});

// 25 "Search" tools in earlier categories, then the exact match last.
const groups: CatalogOptionGroup[] = [
  ...Array.from({ length: 25 }, (_, i) => ({
    category: `cat${i}`,
    label: `Category ${i}`,
    options: [option(`cat${i}`, `Searcher${i}`, `Searcher ${i}`)],
  })),
  {
    category: "last",
    label: "Last",
    options: [option("last", "Search", "Search")],
  },
];

const renderPicker = (
  pendingType: string | null,
  onPick: (option: CatalogOption) => Promise<boolean>,
) => (
  <ToolPicker
    groups={groups}
    isLoading={false}
    pendingType={pendingType}
    error={null}
    disabled={false}
    usePortal={false}
    onPick={onPick}
    onClose={jest.fn()}
  />
);

beforeAll(() => {
  Element.prototype.scrollIntoView = jest.fn();
});

describe("ToolPicker highlight and scroll", () => {
  it("should_scroll_the_list_to_the_top_and_highlight_the_best_match_on_a_new_query", async () => {
    const user = userEvent.setup();
    render(renderPicker(null, jest.fn().mockResolvedValue(true)));
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    const list = screen.getByRole("listbox");
    list.scrollTop = 400;
    expect(list.scrollTop).toBe(400);

    await user.type(screen.getByRole("combobox"), "search");

    await waitFor(() => expect(list.scrollTop).toBe(0));
    const options = screen.getAllByRole("option");
    expect(options).toHaveLength(26);
    expect(options[0]).toHaveAttribute(
      "data-testid",
      "tool-catalog-option-Search",
    );
    expect(options[0]).toHaveAttribute("aria-selected", "true");
  });

  it("should_attach_the_best_match_with_enter_after_a_failed_attach", async () => {
    const onPick = jest.fn().mockResolvedValue(false);
    const user = userEvent.setup();
    const { rerender } = render(renderPicker("Searcher3", onPick));
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    await user.type(screen.getByRole("combobox"), "search");
    expect(
      screen.queryByRole("option", { selected: true }),
    ).not.toBeInTheDocument();

    rerender(renderPicker(null, onPick));
    await waitFor(() =>
      expect(screen.getByTestId("tool-catalog-option-Search")).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    await user.keyboard("{Enter}");

    expect(onPick).toHaveBeenCalledTimes(1);
    expect(onPick.mock.calls[0][0]).toMatchObject({ componentType: "Search" });
  });
});
