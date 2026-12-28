import { PICKER_MATCH_SCORE } from "../tool-catalog.constants";
import type { CatalogOption, CatalogOptionGroup } from "../tool-catalog.types";

const hasAllWords = (text: string, query: string) =>
  query.split(/\s+/).every((word) => text.includes(word));

// Text is lowercased, so a cased letter differs from its upper case.
const isWordCharacter = (char: string) =>
  /\d/.test(char) || char !== char.toUpperCase();

const startsAWord = (text: string, index: number) =>
  index === 0 || !isWordCharacter(text[index - 1]);

const containsAtWordStart = (text: string, query: string) => {
  for (let i = text.indexOf(query); i !== -1; i = text.indexOf(query, i + 1)) {
    if (startsAWord(text, i)) return true;
  }
  return false;
};

/** How well a tool's name, then description, matches a search query (0 = no match). */
export function scoreToolMatch(option: CatalogOption, search: string): number {
  const query = search.trim().toLowerCase();
  const name = option.component.display_name.toLowerCase();
  const description = (option.component.description ?? "").toLowerCase();
  if (name === query) return PICKER_MATCH_SCORE.nameExact;
  if (name.startsWith(query)) return PICKER_MATCH_SCORE.namePrefix;
  if (containsAtWordStart(name, query)) return PICKER_MATCH_SCORE.nameWordStart;
  if (name.includes(query)) return PICKER_MATCH_SCORE.nameContains;
  if (hasAllWords(name, query)) return PICKER_MATCH_SCORE.nameAllWords;
  if (description.includes(query))
    return PICKER_MATCH_SCORE.descriptionContains;
  if (hasAllWords(`${name} ${description}`, query))
    return PICKER_MATCH_SCORE.anyAllWords;
  return PICKER_MATCH_SCORE.none;
}

/**
 * Matching tools, best match first; equal matches keep category order.
 * Depends only on the groups and the query, so typing and pasting agree.
 */
export function rankToolOptions(
  groups: CatalogOptionGroup[],
  search: string,
): CatalogOption[] {
  return groups
    .flatMap((group) => group.options)
    .map((option, position) => ({
      option,
      position,
      score: scoreToolMatch(option, search),
    }))
    .filter(({ score }) => score > PICKER_MATCH_SCORE.none)
    .sort((a, b) => b.score - a.score || a.position - b.position)
    .map(({ option }) => option);
}
