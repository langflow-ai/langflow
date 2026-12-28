import { rankToolOptions, scoreToolMatch } from "../helpers/ranking";
import { PICKER_MATCH_SCORE } from "../tool-catalog.constants";
import type { CatalogOption, CatalogOptionGroup } from "../tool-catalog.types";
import { toolComponent } from "./fixtures";

const option = (
  componentType: string,
  name: string,
  description = "",
): CatalogOption => ({
  componentType,
  category: componentType,
  component: toolComponent(name, { description }),
  isWired: false,
});

const group = (...options: CatalogOption[]): CatalogOptionGroup => ({
  category: options[0].category,
  label: options[0].category,
  options,
});

const types = (options: CatalogOption[]) => options.map((o) => o.componentType);

const webSearch = option("WebSearch", "Web Search", "Search the web.");
const serviceNow = option(
  "ServiceNowSearch",
  "ServiceNow: Search Tickets",
  "Search one ticket table.",
);
const slack = option("SlackSearch", "Slack: Search", "Search messages.");

describe("rankToolOptions", () => {
  it("should_keep_category_order_for_ties_whatever_the_order_of_the_categories", () => {
    const groups = [group(webSearch), group(serviceNow), group(slack)];

    expect(types(rankToolOptions(groups, "search"))).toEqual([
      "WebSearch",
      "ServiceNowSearch",
      "SlackSearch",
    ]);
    expect(types(rankToolOptions([...groups].reverse(), "search"))).toEqual([
      "SlackSearch",
      "ServiceNowSearch",
      "WebSearch",
    ]);
  });

  it("should_give_the_same_ranking_for_a_query_whatever_was_searched_before", () => {
    const groups = [group(webSearch), group(serviceNow), group(slack)];
    const direct = rankToolOptions(groups, "search");

    for (const prefix of ["s", "se", "sea", "sear", "searc"]) {
      rankToolOptions(groups, prefix);
    }

    expect(rankToolOptions(groups, "search")).toEqual(direct);
  });

  it("should_rank_a_word_start_name_match_above_an_inside_word_match_in_an_earlier_category", () => {
    const update = option(
      "ConfluenceUpdatePage",
      "Confluence: Update Page",
      "Update a page.",
    );
    const currentDate = option("CurrentDate", "Current Date");

    expect(
      types(rankToolOptions([group(update), group(currentDate)], "date")),
    ).toEqual(["CurrentDate", "ConfluenceUpdatePage"]);
  });

  it("should_rank_a_name_prefix_above_a_later_word_start", () => {
    const groups = [group(webSearch), group(serviceNow)];

    expect(types(rankToolOptions(groups, "se"))).toEqual([
      "ServiceNowSearch",
      "WebSearch",
    ]);
  });

  it("should_find_a_tool_by_its_description_alone_below_name_matches", () => {
    const calculator = option("Calculator", "Calculator", "Evaluate math.");
    const web = option("WebSearch", "Web Search", "Find a calculator online.");

    expect(
      types(rankToolOptions([group(web), group(calculator)], "calculator")),
    ).toEqual(["Calculator", "WebSearch"]);
  });

  it("should_hide_tools_that_match_neither_name_nor_description", () => {
    const groups = [group(webSearch), group(serviceNow), group(slack)];

    expect(rankToolOptions(groups, "zzzqqq")).toEqual([]);
    expect(rankToolOptions([], "search")).toEqual([]);
  });

  it("should_rank_every_match_of_a_large_catalog_without_dropping_any", () => {
    const many = Array.from({ length: 60 }, (_, i) =>
      option(`Tool${i}`, `Search Tool ${i}`),
    );

    expect(types(rankToolOptions([group(...many)], "search"))).toEqual(
      types(many),
    );
  });
});

describe("scoreToolMatch", () => {
  it("should_match_a_word_start_after_punctuation_but_not_inside_a_word", () => {
    expect(scoreToolMatch(slack, "search")).toBe(
      PICKER_MATCH_SCORE.nameWordStart,
    );
    expect(scoreToolMatch(option("X", "Research Notes"), "search")).toBe(
      PICKER_MATCH_SCORE.nameContains,
    );
    expect(scoreToolMatch(option("X", "Résumé Parser"), "sumé")).toBe(
      PICKER_MATCH_SCORE.nameContains,
    );
  });

  it("should_treat_regex_characters_in_the_query_as_plain_text", () => {
    expect(scoreToolMatch(option("X", "C++ (beta)"), "(beta")).toBe(
      PICKER_MATCH_SCORE.nameWordStart,
    );
    expect(scoreToolMatch(option("X", "Calculator"), "[")).toBe(
      PICKER_MATCH_SCORE.none,
    );
  });

  it("should_not_match_a_tool_with_no_description_by_description", () => {
    const bare: CatalogOption = {
      ...webSearch,
      component: toolComponent("Web Search", { description: undefined }),
    };

    expect(scoreToolMatch(bare, "the web")).toBe(PICKER_MATCH_SCORE.none);
  });
});
