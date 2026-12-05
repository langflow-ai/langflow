const HUE_COUNT = 36;
const HUE_OFFSET = 20;
const COLOR_COUNT = HUE_COUNT * 2;
const UINT32_RANGE = 0x1_0000_0000;

/** Stable, theme-aware color for an author's avatars and edit highlights. */
export function authorColor(key: string, alpha?: number): string {
  // Use the full unsigned FNV-1a hash to assign one of 36 hues at two lightness levels.
  let hash = 0x811c9dc5;
  for (const char of key) {
    hash = Math.imul(hash ^ char.charCodeAt(0), 0x01000193);
  }

  const slot = Math.floor(((hash >>> 0) / UINT32_RANGE) * COLOR_COUNT);
  const hue = ((slot % HUE_COUNT) * (360 / HUE_COUNT) + HUE_OFFSET) % 360;
  const lightness =
    slot < HUE_COUNT
      ? "--author-color-lightness"
      : "--author-color-lightness-alt";
  const opacity = alpha === undefined ? "" : ` / ${alpha}`;

  return `oklch(var(${lightness}) var(--author-color-chroma) ${hue}${opacity})`;
}
