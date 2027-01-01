import { expect, test } from "../../fixtures";
import { openBlankFlow } from "../../utils/flow/open-blank-flow";

const TRIGGERS = [
  "whatsapp: on message or status",
  "whatsapp: on message received",
  "whatsapp: on message sent",
  "whatsapp: on message delivered",
  "whatsapp: on message read",
  "whatsapp: on message failed",
  "whatsapp: on message deleted",
];
const ACTIONS = [
  "whatsapp: send text",
  "whatsapp: send template",
  "whatsapp: reply to message",
];

test(
  "sidebar lists every WhatsApp trigger with the trigger marker and its actions without it",
  { tag: ["@release", "@components", "@workspace"] },
  async ({ page }) => {
    await openBlankFlow(page);

    await page.getByTestId("sidebar-search-input").fill("whatsapp");
    for (const name of TRIGGERS) {
      const row = page.getByTestId(`whatsapp_${name}_draggable`);
      await expect(row).toBeVisible({ timeout: 30000 });
      await expect(row.getByTestId("sidebar-trigger-icon")).toBeVisible();
    }
    for (const name of ACTIONS) {
      const row = page.getByTestId(`whatsapp_${name}_draggable`);
      await expect(row).toBeVisible();
      await expect(row.getByTestId("sidebar-trigger-icon")).toHaveCount(0);
    }
  },
);
