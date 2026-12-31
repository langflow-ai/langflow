import i18n, { loadLanguage } from "@/i18n";

jest.unmock("react-i18next");

// Spanish, French, and Portuguese pick the `many` plural form for counts such
// as 1000000. Without that form a truncation notice falls back to English.
it.each([
  [
    "es",
    "Truncado (originalmente 1000000 caracteres)",
    "Truncado (originalmente 1000000 elementos)",
  ],
  [
    "fr",
    "Tronqué (initialement 1000000 caractères)",
    "Tronqué (initialement 1000000 éléments)",
  ],
  [
    "pt",
    "Truncado (originalmente 1000000 caracteres)",
    "Truncado (originalmente 1000000 itens)",
  ],
])(
  "translates truncation notices for a million in %s",
  async (language, characters, items) => {
    await loadLanguage(language);
    expect(
      i18n.t("structuredValue.truncatedCharacters", {
        count: 1000000,
        lng: language,
      }),
    ).toBe(characters);
    expect(
      i18n.t("structuredValue.truncatedItems", {
        count: 1000000,
        lng: language,
      }),
    ).toBe(items);
  },
);
