import type { Locator } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";

const MENU_ITEMS = [
  "canvas_controls_dropdown_docs",
  "canvas_controls_dropdown_shortcuts",
  "canvas_controls_dropdown_report_a_bug",
  "canvas_controls_dropdown_get_langflow_desktop",
  "canvas_controls_dropdown_enable_smart_guides",
];

async function box(locator: Locator) {
  await expect(locator).toBeVisible();
  const rect = await locator.boundingBox();
  expect(rect).not.toBeNull();
  return rect!;
}

test(
  "canvas help menu items keep a small icon apart from the label",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    await awaitBootstrapTest(page);
    await page.getByTestId("blank-flow").click();

    await page.getByTestId("canvas_controls_dropdown_help").click();
    for (const testId of MENU_ITEMS) {
      const item = page.getByTestId(testId);
      // The leading icon is the item's own svg child; it loads lazily.
      const icon = await box(item.locator(":scope > svg"));
      const label = await box(
        item.locator("span").filter({ hasText: /\S/ }).last(),
      );

      expect(icon.width).toBeLessThanOrEqual(16);
      expect(icon.x + icon.width).toBeLessThanOrEqual(label.x - 4);
    }

    const smartGuides = page.getByTestId(
      "canvas_controls_dropdown_enable_smart_guides",
    );
    const wasChecked =
      (await smartGuides.getAttribute("aria-checked")) === "true";
    if (!wasChecked) await smartGuides.click();
    await expect(smartGuides).toHaveAttribute("aria-checked", "true");

    const icon = await box(smartGuides.locator(":scope > svg"));
    const check = await box(smartGuides.locator("span").first().locator("svg"));
    expect(check.x).toBeGreaterThanOrEqual(icon.x + icon.width);

    if (!wasChecked) await smartGuides.click();
  },
);

test(
  "sticky note button dims again once the note is placed",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    await awaitBootstrapTest(page);
    await page.getByTestId("blank-flow").click();

    await page.getByTestId("canvas-add-note-button").click();
    await expect(page.locator(".react-flow__node-noteNode")).toHaveCount(1);
    await page.mouse.move(0, 0);

    const color = (testId: string) =>
      page
        .getByTestId(testId)
        .locator("svg")
        .first()
        .evaluate((icon) => getComputedStyle(icon).color);
    await expect
      .poll(() => color("canvas-add-note-button"))
      .toBe(await color("canvas_controls_dropdown_help"));
  },
);
