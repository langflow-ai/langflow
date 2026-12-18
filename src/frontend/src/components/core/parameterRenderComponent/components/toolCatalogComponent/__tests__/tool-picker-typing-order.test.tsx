import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ToolPicker } from "../components/tool-picker";
import type { CatalogOption, CatalogOptionGroup } from "../tool-catalog.types";
import { toolComponent } from "./fixtures";

const option = (
  category: string,
  componentType: string,
  name: string,
  description: string,
): CatalogOption => ({
  componentType,
  category,
  component: toolComponent(name, { description }),
  isWired: false,
});

// Sidebar order: Web Search's category comes before ServiceNow's.
const groups: CatalogOptionGroup[] = [
  {
    category: "data_source",
    label: "Data Sources",
    options: [
      option("data_source", "WebSearch", "Web Search", "Search the web."),
    ],
  },
  {
    category: "servicenow",
    label: "ServiceNow",
    options: [
      option(
        "servicenow",
        "ServiceNowSearch",
        "ServiceNow: Search Tickets",
        "Search one ticket table.",
      ),
    ],
  },
];

const renderPicker = (pendingType: string | null = null) =>
  render(
    <ToolPicker
      groups={groups}
      isLoading={false}
      pendingType={pendingType}
      error={null}
      disabled={false}
      usePortal={false}
      onPick={jest.fn().mockResolvedValue(true)}
      onClose={jest.fn()}
    />,
  );

const optionTypes = () =>
  screen
    .getAllByRole("option")
    .map((o) =>
      o.getAttribute("data-testid")?.replace("tool-catalog-option-", ""),
    );

beforeAll(() => {
  Element.prototype.scrollIntoView = jest.fn();
});

describe("ToolPicker tie order while typing", () => {
  it("should_keep_category_order_for_ties_when_an_earlier_keystroke_ranked_a_later_tool_higher", async () => {
    const user = userEvent.setup();
    renderPicker();
    await user.click(screen.getByRole("button", { name: "Add tool" }));

    // "se" is a name prefix of ServiceNow only; "search" ties both names.
    await user.type(screen.getByRole("combobox"), "search");

    await waitFor(() =>
      expect(optionTypes()).toEqual(["WebSearch", "ServiceNowSearch"]),
    );
    expect(screen.getByTestId("tool-catalog-option-WebSearch")).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("should_give_the_same_order_whether_the_query_is_typed_or_pasted", async () => {
    const user = userEvent.setup();
    renderPicker();
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    await user.click(screen.getByRole("combobox"));
    await user.paste("search");
    await waitFor(() => expect(optionTypes()).toHaveLength(2));
    const pasted = optionTypes();

    await user.clear(screen.getByRole("combobox"));
    await user.type(screen.getByRole("combobox"), "search");
    await waitFor(() => expect(optionTypes()).toEqual(pasted));
  });

  it("should_rank_and_highlight_the_best_match_after_an_attach_typed_during_fails", async () => {
    // API Request's category comes first, but "url" is URL's exact name.
    const urlGroups: CatalogOptionGroup[] = [
      {
        category: "data_source",
        label: "Data Sources",
        options: [
          option("data_source", "APIRequest", "API Request", "Call any URL."),
        ],
      },
      {
        category: "utilities",
        label: "Utilities",
        options: [option("utilities", "URLComponent", "URL", "Fetch a page.")],
      },
    ];
    const picker = (pendingType: string | null) => (
      <ToolPicker
        groups={urlGroups}
        isLoading={false}
        pendingType={pendingType}
        error={pendingType ? null : "Could not add the tool."}
        disabled={false}
        usePortal={false}
        onPick={jest.fn().mockResolvedValue(false)}
        onClose={jest.fn()}
      />
    );
    const user = userEvent.setup();
    const { rerender } = render(picker("CurrentDate"));
    await user.click(screen.getByRole("button", { name: "Add tool" }));
    await user.type(screen.getByRole("combobox"), "url");

    // The attach fails: the picker stays open and every option is enabled again.
    rerender(picker(null));

    await waitFor(() =>
      expect(optionTypes()).toEqual(["URLComponent", "APIRequest"]),
    );
    expect(
      screen.getByTestId("tool-catalog-option-URLComponent"),
    ).toHaveAttribute("aria-selected", "true");
  });
});
