import i18next from "i18next";
import { initReactI18next } from "react-i18next";
import en from "./locales/en.json";

const SUPPORTED_LANGUAGES = [
  "en",
  "de",
  "es",
  "fa",
  "fr",
  "ja",
  "ko",
  "pt",
  "tr",
  "zh-Hans",
] as const;

/** Right-to-left locales that need `dir="rtl"` on the document. */
const RTL_LANGUAGES: readonly string[] = ["fa"];

const normalizeLanguage = (lang?: string | null): string => {
  if (!lang) return "en";

  if (
    SUPPORTED_LANGUAGES.includes(lang as (typeof SUPPORTED_LANGUAGES)[number])
  ) {
    return lang;
  }

  const lowerLang = lang.toLowerCase();

  if (["zh-hans", "zh-cn", "zh-sg"].includes(lowerLang)) {
    return "zh-Hans";
  }

  const baseLang = lang.split("-")[0];

  if (
    SUPPORTED_LANGUAGES.includes(
      baseLang as (typeof SUPPORTED_LANGUAGES)[number],
    )
  ) {
    return baseLang;
  }

  return "en";
};

export const detectedLang = normalizeLanguage(
  localStorage.getItem("languagePreference") || "en",
);

const i18n = i18next.createInstance();

// i18next hardcodes a Locize promotional message via console.info during init.
// Suppress it by temporarily replacing console.info for the synchronous init call.
const _consoleInfo = console.info.bind(console);
console.info = () => {};
i18n.use(initReactI18next).init({
  resources: {
    en: { translation: en },
  },
  lng: detectedLang,
  fallbackLng: "en",
  returnNull: false,
  returnEmptyString: false,
  interpolation: {
    escapeValue: false,
  },
});
console.info = _consoleInfo;

/**
 * Keeps `<html lang>` in sync with the active locale so assistive technology
 * applies the right pronunciation rules (WCAG 3.1.1 Language of Page).
 * `index.html` only ever ships the hard-coded default.
 */
const syncDocumentLanguage = (lang: string) => {
  document.documentElement.lang = lang;
  document.documentElement.dir = RTL_LANGUAGES.includes(lang) ? "rtl" : "ltr";
};

syncDocumentLanguage(detectedLang);
i18n.on("languageChanged", syncDocumentLanguage);

export async function loadLanguage(lang: string): Promise<void> {
  if (lang === "en") return;
  if (i18n.hasResourceBundle(lang, "translation")) return;
  try {
    const messages = await import(`./locales/${lang}.json`);
    i18n.addResourceBundle(lang, "translation", messages.default);
  } catch {
    // Unknown locale — no bundle file exists. i18next's fallbackLng: "en" takes over.
  }
}

export default i18n;
