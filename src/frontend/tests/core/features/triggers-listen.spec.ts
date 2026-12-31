import type { Locator } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { placeWebhookTrigger } from "../../utils/trigger-canvas";
import { installTriggerMocks } from "../../utils/trigger-mocks";

const TRIGGER_ID = "trg-listen-e2e";

async function startListening(node: Locator) {
  await node.getByTestId("trigger-node-badge").click();
  await node.getByTestId("trigger-node-listen").click();
  await expect(node.getByTestId("trigger-node-popover")).toBeHidden();
}

test.describe("Listen for a test event", () => {
  test(
    "user listens, a real event arrives, and the drawer opens on it",
    { tag: ["@release", "@workspace", "@api"] },
    async ({ page }) => {
      const server = await installTriggerMocks(page);
      const node = await placeWebhookTrigger(page, server, {
        triggerId: TRIGGER_ID,
        flowName: "Partner intake",
      });

      const listen = node.getByTestId("trigger-listen");
      await expect(listen).toHaveAttribute("data-state", "idle", {
        timeout: 10_000,
      });
      await expect(listen).toContainText("runs the flow automatically");
      await expect(node).toContainText("Send signed requests to this URL");
      await expect(node.getByTestId("trigger-node-listen")).toHaveCount(0);
      await startListening(node);

      // The next poll shows the open window: a status, a countdown, and Stop.
      // A click does not wait for its request, so check the write after the
      // state it produces.
      await expect(listen).toHaveAttribute("data-state", "listening");
      expect(server.writes).toContain(`POST /triggers/${TRIGGER_ID}/capture`);
      await expect(node.getByTestId("trigger-listen-status")).toContainText(
        "Listening for an event…",
      );
      await expect(node.getByRole("timer")).toContainText(/Stops in \d+:\d\d/);
      await expect(node.getByTestId("trigger-listen-stop")).toBeVisible();
      await expect(node.getByTestId("trigger-node-badge")).toHaveAccessibleName(
        "Trigger state: Listening. Show details.",
      );

      // A real event lands; this tab started listening, so the drawer opens
      // on it.
      const event = server.deliver(TRIGGER_ID, { order_id: "ord-42" });
      const drawer = page.getByTestId("trigger-events-drawer");
      await expect(drawer).toBeVisible({ timeout: 10_000 });
      const row = drawer.getByTestId(`trigger-event-${event.id}`);
      await expect(row).toHaveAttribute("aria-current", "true");
      await expect(row.getByTestId("trigger-event-sample")).toBeVisible();
      const payload = drawer.getByTestId("trigger-event-payload");
      await expect(
        payload.getByText("order_id", { exact: true }),
      ).toBeVisible();
      await expect(payload.getByText("ord-42")).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(drawer).toBeHidden();

      await expect(listen).toHaveAttribute("data-state", "captured");
      await expect(node.getByTestId("trigger-listen-status")).toContainText(
        "Captured an event from Webhook.",
      );

      // View sample remains available through the badge after the drawer closes.
      await expect(node.getByTestId("trigger-listen-view-sample")).toHaveCount(
        0,
      );
      await node.getByTestId("trigger-node-badge").click();
      await node.getByTestId("trigger-listen-view-sample").click();
      await expect(drawer).toBeVisible();
      await expect(
        drawer.getByTestId(`trigger-event-${event.id}`),
      ).toHaveAttribute("aria-current", "true");
    },
  );

  test(
    "a synthetic test leaves the window open and fits its tag in the event list",
    { tag: ["@release", "@workspace", "@api"] },
    async ({ page }) => {
      const server = await installTriggerMocks(page);
      const node = await placeWebhookTrigger(page, server, {
        triggerId: TRIGGER_ID,
        flowName: "Partner intake",
      });
      await node.getByTestId("trigger-node-badge").click();
      const popover = node.getByTestId("trigger-node-popover");
      await expect(popover).toBeFocused();
      const tooltip = page.getByRole("tooltip");
      await expect(tooltip).toHaveCount(0);
      const send = popover.getByTestId("trigger-node-test");
      // The canvas can move the popover as it fits the node to the viewport.
      await expect(async () => {
        await send.hover();
        await expect(tooltip).toHaveText(
          "Runs the flow with a synthetic example event.",
          { timeout: 1500 },
        );
      }).toPass({ timeout: 10_000 });
      await popover.getByTestId("trigger-node-listen").click();
      await expect(popover).toBeHidden();
      await expect(node.getByTestId("trigger-listen-status")).toContainText(
        "Only real events from the provider are captured.",
      );
      await node.getByTestId("trigger-node-badge").click();
      await send.click();
      await expect(
        page.getByText("Sent a test event to Webhook"),
      ).toBeVisible();
      await popover.getByTestId("trigger-node-events").click();

      const events = page.getByTestId("trigger-events-page");
      const row = events.getByTestId(`trigger-event-${server.events[0].id}`);
      const tag = row.getByText("Test (synthetic)", { exact: true });
      await expect(tag).toBeVisible();
      expect(
        await tag.evaluate(
          (element) => element.scrollHeight <= element.clientHeight,
        ),
      ).toBe(true);
      expect(
        await row.evaluate(
          (element) => element.scrollWidth <= element.clientWidth,
        ),
      ).toBe(true);
      await expect(row.getByTestId("trigger-event-sample")).toHaveCount(0);
      await page.getByTestId("sidebar-nav-components").click();
      await expect(events).toBeHidden();
      await expect(node.getByTestId("trigger-listen")).toHaveAttribute(
        "data-state",
        "listening",
      );
      await expect(node.getByTestId("trigger-listen-stop")).toBeVisible();
    },
  );

  test(
    "user stops listening, and a window that runs out says what to check",
    { tag: ["@release", "@workspace", "@api"] },
    async ({ page }) => {
      const server = await installTriggerMocks(page);
      const node = await placeWebhookTrigger(page, server, {
        triggerId: TRIGGER_ID,
        flowName: "Partner intake",
      });
      const listen = node.getByTestId("trigger-listen");
      const status = node.getByTestId("trigger-listen-status");

      await startListening(node);
      await expect(listen).toHaveAttribute("data-state", "listening", {
        timeout: 10_000,
      });
      await node.getByTestId("trigger-listen-stop").click();
      await expect(listen).toHaveAttribute("data-state", "canceled");
      expect(server.writes).toContain(`DELETE /triggers/${TRIGGER_ID}/capture`);
      await expect(status).toContainText("Stopped listening.");
      server.deliver(TRIGGER_ID, { order_id: "after-stop" });
      await node.getByTestId("trigger-node-view-events").click();
      const events = page.getByTestId("trigger-events-page");
      await expect(events.getByText("after-stop")).toBeVisible();
      await expect(events.getByTestId("trigger-event-sample")).toHaveCount(0);
      await page.getByTestId("sidebar-nav-components").click();
      await expect(events).toBeHidden();

      await startListening(node);
      await expect(listen).toHaveAttribute("data-state", "listening");
      server.expireCapture(TRIGGER_ID);
      await expect(listen).toHaveAttribute("data-state", "timed_out");
      await expect(status).toContainText(
        "No event arrived in 10 minutes. Check that Webhook is sending events to this trigger, then listen again.",
      );
      await expect(node.getByRole("timer")).toHaveCount(0);
    },
  );

  test(
    "user listens on a paused trigger, the event is kept, and the trigger goes back",
    { tag: ["@release", "@workspace", "@api"] },
    async ({ page }) => {
      const server = await installTriggerMocks(page);
      const node = await placeWebhookTrigger(page, server, {
        triggerId: TRIGGER_ID,
        flowName: "Partner intake",
        state: "paused",
      });
      const listen = node.getByTestId("trigger-listen");
      const status = node.getByTestId("trigger-listen-status");
      const enabled = node.getByTestId("trigger-node-enabled");

      // Paused by its owner, the trigger can still listen: it is armed for
      // the window only, and the switch keeps saying it is off.
      await expect(listen).toHaveAttribute("data-state", "idle", {
        timeout: 10_000,
      });
      await expect(enabled).not.toBeChecked();
      await expect(listen).toContainText("without running the flow");
      await startListening(node);
      await expect(listen).toHaveAttribute("data-state", "listening");
      expect(server.writes).toContain(`POST /triggers/${TRIGGER_ID}/capture`);
      expect(server.captures[0]?.mode).toBe("sample_only");
      await expect(status).toContainText(
        "The flow won't run. The event is kept as a sample.",
      );
      await expect(enabled).not.toBeChecked();

      // The event is kept without running the flow, and the drawer opens on it.
      const event = server.deliver(TRIGGER_ID, { order_id: "ord-7" });
      expect(event.state).toBe("skipped");
      expect(event.job_id).toBeNull();
      const drawer = page.getByTestId("trigger-events-drawer");
      await expect(drawer).toBeVisible({ timeout: 10_000 });
      await expect(
        drawer.getByTestId(`trigger-event-${event.id}`),
      ).toHaveAttribute("aria-current", "true");
      await expect(
        drawer.getByTestId("trigger-event-payload").getByText("ord-7"),
      ).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(drawer).toBeHidden();
      await expect(listen).toHaveAttribute("data-state", "captured");
      await expect(status).toContainText(
        "Saved as a sample. The flow didn't run.",
      );
      await expect
        .poll(() => server.triggers.get(TRIGGER_ID)?.state)
        .toBe("paused");

      // Stopping a second window puts the trigger back right away.
      await startListening(node);
      await expect(listen).toHaveAttribute("data-state", "listening");
      expect(server.triggers.get(TRIGGER_ID)?.state).toBe("active");
      await node.getByTestId("trigger-listen-stop").click();
      await expect(listen).toHaveAttribute("data-state", "canceled");
      await expect
        .poll(() => server.triggers.get(TRIGGER_ID)?.state)
        .toBe("paused");
      await expect(enabled).not.toBeChecked();
    },
  );

  test(
    "an admin-paused trigger keeps Listen focusable and says why it is blocked",
    { tag: ["@release", "@workspace"] },
    async ({ page }) => {
      const server = await installTriggerMocks(page);
      const node = await placeWebhookTrigger(page, server, {
        triggerId: TRIGGER_ID,
        flowName: "Partner intake",
        state: "paused",
        admin_paused_at: "2026-10-16T09:00:00Z",
      });

      const reason =
        "An admin paused this trigger. Resume it before listening for a sample.";
      await expect(node.getByTestId("trigger-listen")).toContainText(reason);
      await node.getByTestId("trigger-node-badge").click();
      const start = node.getByTestId("trigger-node-listen");
      await expect(start).toHaveAttribute("aria-disabled", "true", {
        timeout: 10_000,
      });
      await expect(start).toHaveAccessibleDescription(reason);
      await start.click({ force: true });
      expect(server.writes).not.toContain(
        `POST /triggers/${TRIGGER_ID}/capture`,
      );
      await page.keyboard.press("Escape");
      await expect(node.getByTestId("trigger-node-popover")).toBeHidden();
      await node.getByTestId("trigger-node-enabled").click();
      await expect(node.getByTestId("trigger-listen")).not.toContainText(
        reason,
      );
      await startListening(node);
      await expect(node.getByTestId("trigger-listen")).toHaveAttribute(
        "data-state",
        "listening",
      );
      expect(server.captures[0]?.mode).toBe("observe");
    },
  );
});
