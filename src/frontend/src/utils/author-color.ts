import { getAuthorColorToken } from "@/customization/utils/author-colors";

const HUE_COUNT = 36;
const COLOR_COUNT = HUE_COUNT * 2;
const UINT32_RANGE = 0x1_0000_0000;

/** Stable, theme-aware color for an author's avatars and edit highlights. */
export function authorColor(key: string, alpha?: number): string {
  const token = getAuthorColorToken(key);
  if (token) {
    const color = `hsl(var(${token}))`;
    // Mixing applies opacity to both modern and comma-separated HSL tokens.
    return alpha === undefined
      ? color
      : `color-mix(in srgb, ${color} ${alpha * 100}%, transparent)`;
  }

  // Use the full unsigned FNV-1a hash to assign one of 36 hues at two lightness levels.
  let hash = 0x811c9dc5;
  for (const char of key) {
    hash = Math.imul(hash ^ char.charCodeAt(0), 0x01000193);
  }

  const slot = Math.floor(((hash >>> 0) / UINT32_RANGE) * COLOR_COUNT);
  const hue = (slot % HUE_COUNT) * (360 / HUE_COUNT);
  const lightness =
    slot < HUE_COUNT
      ? "--author-color-lightness"
      : "--author-color-lightness-alt";
  const opacity = alpha === undefined ? "" : ` / ${alpha}`;

  return `hsl(${hue} var(--author-color-saturation) var(${lightness})${opacity})`;
}
