import { expect, type LangflowPage, test } from "../fixtures";
import { adjustScreenView } from "../utils/adjust-screen-view";
import { awaitBootstrapTest } from "../utils/await-bootstrap-test";
import { addComponentFromSidebar } from "../utils/flow/add-component-from-sidebar";
import { openParametersPanel } from "../utils/open-advanced-options";
import {
  buildMockRun,
  installRunInspectionMocks,
} from "../utils/run-inspection-mocks";

const LATEST_RUN = "44444444-4444-4444-8444-444444444444";
const OLDER_RUN = "55555555-5555-4555-8555-555555555555";

const chatOutput = (text: string) => ({
  ChatOutput: {
    inputs: {
      input_value: text,
      sender: "Machine",
      data_template: "{text}",
      should_store_message: true,
    },
    outputs: {
      message: { text, sender: "Machine", properties: { state: "complete" } },
    },
  },
});

async function disableAnimations(page: LangflowPage) {
  await page.addStyleTag({
    content: `
      *,
      *::before,
      *::after {
        animation-duration: 0s !important;
        animation-delay: 0s !important;
        transition-duration: 0s !important;
        transition-delay: 0s !important;
        scroll-behavior: auto !important;
      }
    `,
  });
}

/** A blank flow with Chat Output, its Run data tab open on a recorded run. */
async function openRunData(page: LangflowPage) {
  await installRunInspectionMocks(page, {
    runs: [
      buildMockRun({
        run_id: LATEST_RUN,
        started_at: "2026-12-09T10:45:00Z",
      }),
      buildMockRun({
        run_id: OLDER_RUN,
        started_at: "2026-12-09T10:42:00Z",
        status: "error",
        trigger_event_id: "evt-a11y",
      }),
    ],
    records: {
      [LATEST_RUN]: chatOutput("Latest answer"),
      [OLDER_RUN]: chatOutput("Older answer"),
    },
  });
  await awaitBootstrapTest(page);
  await page.getByTestId("blank-flow").click();
  await addComponentFromSidebar(page, {
    search: "chat output",
    testId: "input_outputChat Output",
    position: { x: 300, y: 200 },
  });
  await adjustScreenView(page);
  await disableAnimations(page);

  await page.getByTestId("title-Chat Output").click();
  await openParametersPanel(page);
  await page.getByTestId("inspection-panel-tab-run-data").click();
  const tab = page.getByTestId("run-data-tab");
  await expect(tab.getByTestId("run-data-output-message")).toContainText(
    "Latest answer",
  );
  return tab;
}

test.describe("Run data accessibility", () => {
  test(
    "scans the Run data tab and picks a run from the keyboard",
    { tag: ["@release", "@workspace"] },
    async ({ page }) => {
      const tab = await openRunData(page);
      await expect(
        page.getByRole("tab", { name: "Run data", selected: true }),
      ).toBeVisible();

      await page.runA11yScan("canvas-run-data-tab");

      // The run selector is a menu button: Enter opens it, the arrow keys
      // move through the runs, and Enter pins one.
      const selector = tab.getByTestId("run-data-run-selector");
      await selector.focus();
      await page.keyboard.press("Enter");
      const menu = page.getByTestId("run-data-run-menu");
      await expect(menu).toBeVisible();
      await expect(
        page.getByRole("menuitemradio", { name: /Latest run/ }),
      ).toHaveAttribute("aria-checked", "true");

      await page.runA11yScan("canvas-run-data-run-menu");

      const older = page.getByTestId(`run-data-run-option-${OLDER_RUN}`);
      await expect(older).toContainText("Started by a trigger");
      for (let step = 0; step < 4; step += 1) {
        if (
          await older.evaluate((element) => element === document.activeElement)
        ) {
          break;
        }
        await page.keyboard.press("ArrowDown");
      }
      await expect(older).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(menu).toBeHidden();
      await expect(selector).toBeFocused();
      await expect(tab.getByTestId("run-data-output-message")).toContainText(
        "Older answer",
      );
      await expect(page.getByTestId("pinned-run-chip")).toBeVisible();
    },
  );

  test(
    "scans the expanded Run data dialog",
    { tag: ["@release", "@workspace"] },
    async ({ page }) => {
      const tab = await openRunData(page);

      await tab.getByTestId("run-data-expand").click();
      const dialog = page.getByRole("dialog", {
        name: /Run data: Chat Output/,
      });
      await expect(dialog).toBeVisible();
      await expect(
        dialog.getByTestId("run-data-dialog-output-message"),
      ).toContainText("Latest answer");

      await page.runA11yScan("canvas-run-data-dialog");

      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      await expect(tab.getByTestId("run-data-expand")).toBeFocused();
    },
  );
});
