import { expect, test } from "../../fixtures";
import { placeWebhookTrigger } from "../../utils/trigger-canvas";
import { installTriggerMocks } from "../../utils/trigger-mocks";

const TRIGGER_ID = "trg-listen-e2e";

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
      await node.getByTestId("trigger-listen-start").click();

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
      await expect(node.getByTestId("trigger-node-badge")).toContainText(
        "Listening",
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

      // View sample reopens the same event.
      await node.getByTestId("trigger-listen-view-sample").click();
      await expect(drawer).toBeVisible();
      await expect(
        drawer.getByTestId(`trigger-event-${event.id}`),
      ).toHaveAttribute("aria-current", "true");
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

      await node.getByTestId("trigger-listen-start").click();
      await expect(listen).toHaveAttribute("data-state", "listening", {
        timeout: 10_000,
      });
      await node.getByTestId("trigger-listen-stop").click();
      await expect(listen).toHaveAttribute("data-state", "canceled");
      expect(server.writes).toContain(`DELETE /triggers/${TRIGGER_ID}/capture`);
      await expect(status).toContainText("Stopped listening.");

      await node.getByTestId("trigger-listen-start").click();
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
      await node.getByTestId("trigger-listen-start").click();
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
      await node.getByTestId("trigger-listen-start").click();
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

      const start = node.getByTestId("trigger-listen-start");
      await expect(start).toHaveAttribute("aria-disabled", "true", {
        timeout: 10_000,
      });
      await expect(start).toHaveAccessibleDescription(
        "Resume the trigger first.",
      );
      await start.click({ force: true });
      expect(server.writes).not.toContain(
        `POST /triggers/${TRIGGER_ID}/capture`,
      );
    },
  );
});
