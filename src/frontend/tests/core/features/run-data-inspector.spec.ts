import { expect, type LangflowPage, test } from "../../fixtures";
import { adjustScreenView } from "../../utils/adjust-screen-view";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";
import { TIMEOUTS } from "../../utils/constants/timeouts";
import { addComponentFromSidebar } from "../../utils/flow/add-component-from-sidebar";
import { openParametersPanel } from "../../utils/open-advanced-options";
import {
  buildMockRun,
  installRunInspectionMocks,
  type MockExecution,
  type RunInspectionMockServer,
} from "../../utils/run-inspection-mocks";
import { placeScheduleTrigger } from "../../utils/trigger-canvas";
import {
  installTriggerMocks,
  TEST_TRIGGER_POLLING_INTERVAL,
} from "../../utils/trigger-mocks";
import { navigateToTriggersSettings } from "../../utils/trigger-settings";

const FIRST_RUN = "11111111-1111-4111-8111-111111111111";
const SECOND_RUN = "22222222-2222-4222-8222-222222222222";
const TRIGGER_RUN = "33333333-3333-4333-8333-333333333333";

const chat = (text: string): Record<string, MockExecution> => ({
  ChatInput: {
    inputs: { input_value: text, sender: "User" },
    outputs: { message: { text, sender: "User" } },
  },
  ChatOutput: {
    inputs: { input_value: text, sender: "Machine" },
    outputs: { message: { text, sender: "Machine" } },
  },
});

const runs = [
  buildMockRun({ run_id: SECOND_RUN, started_at: "2026-12-09T10:45:00Z" }),
  buildMockRun({ run_id: FIRST_RUN, started_at: "2026-12-09T10:42:00Z" }),
];

const records = {
  [FIRST_RUN]: chat("First message"),
  [SECOND_RUN]: chat("Second message"),
};

const nodeOf = (page: LangflowPage, type: string) =>
  page.locator(`.react-flow__node[data-id^="${type}-"]`);

/** Selects a component and shows its **Run data** tab. */
async function inspect(page: LangflowPage, title: string) {
  await page.getByTestId(`title-${title}`).click();
  await openParametersPanel(page);
  const tab = page.getByTestId("inspection-panel-tab-run-data");
  if ((await tab.count()) > 0) await tab.click();
  return page.getByTestId("run-data-tab");
}

/** How many nodes the open flow has on the server. */
const savedNodeCount = (page: LangflowPage) => async () => {
  const flowId = new URL(page.url()).pathname.match(/\/flow\/([^/]+)/)?.[1];
  const response = await page.request.get(`/api/v1/flows/${flowId}`);
  const flow = await response.json();
  return flow?.data?.nodes?.length ?? 0;
};

const runParam = (page: LangflowPage) =>
  new URL(page.url()).searchParams.get("run");

/** The record requests for one component type, as `run component` pairs. */
const requestsFor = (server: RunInspectionMockServer, type: string) =>
  server.recordRequests.filter((request) =>
    request.split(" ")[1].startsWith(`${type}-`),
  );

test.describe("Run data inspector", () => {
  test(
    "shows a component's recorded inputs and outputs for the latest or a pinned run",
    { tag: ["@release", "@workspace", "@api"] },
    async ({ page }) => {
      const server = await installRunInspectionMocks(page, { runs, records });
      await awaitBootstrapTest(page);
      await page.getByTestId("blank-flow").click();
      await addComponentFromSidebar(page, {
        search: "chat input",
        testId: "input_outputChat Input",
        position: { x: 100, y: 100 },
      });
      await addComponentFromSidebar(page, {
        search: "chat output",
        testId: "input_outputChat Output",
        position: { x: 600, y: 300 },
      });
      await adjustScreenView(page);
      await expect(nodeOf(page, "ChatOutput")).toBeVisible();

      // Latest run: the newest recorded run until the canvas starts one.
      const tab = await inspect(page, "Chat Output");
      await expect(tab.getByTestId("run-data-run-selector")).toContainText(
        "Latest run",
      );
      await expect(tab.getByTestId("run-data-inputs-tree")).toContainText(
        "Second message",
      );
      await expect(tab.getByTestId("run-data-output-message")).toContainText(
        "Second message",
      );
      expect(runParam(page)).toBeNull();
      await expect(page.getByTestId("pinned-run-chip")).toBeHidden();

      // Pin the older run from the selector.
      await tab.getByTestId("run-data-run-selector").click();
      await page.getByTestId(`run-data-run-option-${FIRST_RUN}`).click();
      await expect(tab.getByTestId("run-data-output-message")).toContainText(
        "First message",
      );
      await expect(tab.getByTestId("run-data-inputs-tree")).toContainText(
        "First message",
      );
      await expect.poll(() => runParam(page)).toBe(FIRST_RUN);
      await expect(page.getByTestId("pinned-run-chip")).toBeVisible();

      // Another component keeps the pinned run.
      await page.getByTestId("title-Chat Input").click();
      await expect(page.getByTestId("run-data-tab")).toContainText(
        "Chat Input",
      );
      await expect(
        page.getByTestId("run-data-tab").getByTestId("run-data-inputs-tree"),
      ).toContainText("First message");
      expect(requestsFor(server, "ChatInput").at(-1)).toMatch(
        new RegExp(`^${FIRST_RUN} `),
      );

      // A reload keeps the pinned run, and the panel opens on Run data. Wait
      // for autosave first, or the reloaded canvas comes back empty.
      await expect
        .poll(savedNodeCount(page), { timeout: TIMEOUTS.standard })
        .toBe(2);
      await page.reload();
      await expect(page.getByTestId("pinned-run-chip")).toBeVisible({
        timeout: TIMEOUTS.standard,
      });
      expect(runParam(page)).toBe(FIRST_RUN);
      await page.getByTestId("title-Chat Output").click();
      const reloaded = page.getByTestId("run-data-tab");
      await expect(
        reloaded.getByTestId("run-data-output-message"),
      ).toContainText("First message");

      // Clearing the pin follows the latest run again.
      await page.getByTestId("pinned-run-chip-clear").click();
      await expect(page.getByTestId("pinned-run-chip")).toBeHidden();
      await expect.poll(() => runParam(page)).toBeNull();
      await expect(
        reloaded.getByTestId("run-data-output-message"),
      ).toContainText("Second message");
    },
  );

  test(
    "Inspect on canvas pins a trigger event's run from the canvas and from Settings",
    { tag: ["@release", "@workspace", "@api"] },
    async ({ page }) => {
      const triggerId = "trg-run-data-e2e";
      const triggers = await installTriggerMocks(page);
      // Registered last, so it answers /config with the trigger poll interval too.
      await installRunInspectionMocks(page, {
        runs: [
          buildMockRun({
            run_id: TRIGGER_RUN,
            started_at: "2026-12-09T09:00:00Z",
            trigger_event_id: "evt-run-data",
          }),
        ],
        records: {},
        config: { trigger_polling_interval: TEST_TRIGGER_POLLING_INTERVAL },
      });
      const node = await placeScheduleTrigger(page, triggers, {
        triggerId,
        flowName: "Morning digest",
      });
      const flowPath = new URL(page.url()).pathname;
      const flowId = flowPath.match(/\/flow\/([^/]+)/)?.[1];
      triggers.events.unshift({
        id: "evt-run-data",
        trigger_id: triggerId,
        dedupe_key: "schedule:2026-12-09T09:00:00Z",
        state: "completed",
        attempt: 1,
        available_at: null,
        payload: { fired_at: "2026-12-09T09:00:00Z" },
        session_id: "session-run-data",
        job_id: TRIGGER_RUN,
        replay_of_event_id: null,
        error: null,
        created_at: "2026-12-09T09:00:00Z",
        updated_at: "2026-12-09T09:00:02Z",
      });

      // Opening a run from Trigger events returns to the same flow.
      await node.getByTestId("trigger-node-badge").click();
      await page.getByTestId("trigger-node-events").click();
      const events = page.getByTestId("trigger-events-page");
      await expect(events).toBeVisible();
      await events.getByTestId("trigger-event-inspect-run").click();
      await expect(events).toBeHidden();
      await expect.poll(() => runParam(page)).toBe(TRIGGER_RUN);
      expect(new URL(page.url()).pathname).toBe(flowPath);
      await expect(page.getByTestId("pinned-run-chip")).toBeVisible();

      await page.getByTestId("pinned-run-chip-clear").click();
      await expect.poll(() => runParam(page)).toBeNull();

      // From Settings: the link opens the trigger's flow with the run pinned.
      await navigateToTriggersSettings(page);
      await page.getByTestId(`trigger-menu-${triggerId}`).click();
      await page.getByTestId("trigger-action-view_events").click();
      const drawer = page.getByTestId("trigger-events-drawer");
      await expect(drawer).toBeVisible();
      await drawer.getByTestId("trigger-event-inspect-run").click();
      await expect(page).toHaveURL(
        new RegExp(`/flow/${flowId}\\?run=${TRIGGER_RUN}$`),
        { timeout: TIMEOUTS.standard },
      );
      await expect(page.getByTestId("pinned-run-chip")).toBeVisible({
        timeout: TIMEOUTS.standard,
      });
    },
  );
});
