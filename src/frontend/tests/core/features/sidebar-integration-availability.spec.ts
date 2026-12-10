import { expect, type LangflowPage, test } from "../../fixtures";
import { adjustScreenView } from "../../utils/adjust-screen-view";
import { TIMEOUTS } from "../../utils/constants/timeouts";
import { openBlankFlow } from "../../utils/flow/open-blank-flow";
import { searchPalette } from "../../utils/trigger-canvas";

const JIRA = {
  provider_id: "jira",
  display_name: "Jira Cloud",
  icon: "Jira",
  reason: "organization_policy",
};
const NEEDS_SLACK =
  "Needs a Slack connection. Add one from the component after you place it.";
const JIRA_TURNED_OFF =
  "Your organization has turned off Jira Cloud. Contact your administrator.";

/**
 * Stand in for an administrator who turned Jira off. The catalog lists Jira as
 * restricted and the palette drops its components, the way the server's
 * policy filters do. Everything else, Slack with no connection included, comes
 * from the real server: a fresh test database has no connections.
 */
async function turnOffJira(page: LangflowPage) {
  await page.route(/\/api\/v1\/integrations\/?(\?.*)?$/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({
      response,
      json: {
        ...body,
        providers: (body.providers ?? []).filter(
          (provider: { provider_id: string }) =>
            provider.provider_id !== JIRA.provider_id,
        ),
        restricted_providers: [...(body.restricted_providers ?? []), JIRA],
      },
    });
  });
  await page.route(/\/api\/v1\/all\/?(\?.*)?$/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    delete body[JIRA.provider_id];
    await route.fulfill({ response, json: body });
  });
}

function slackRows(page: LangflowPage) {
  return {
    trigger: page.getByTestId("slack_slack: on message_draggable"),
    action: page.getByTestId("slack_slack: send message (as user)_draggable"),
  };
}

test.describe("integration availability in the sidebar and on the canvas", () => {
  test.beforeEach(async ({ page }) => {
    // The delayed assistant onboarding popover would take focus mid-test.
    await page.addInitScript(() => {
      localStorage.setItem("langflow-assistant-discovered", "true");
    });
    await turnOffJira(page);
  });

  test(
    "Slack components with no connection say so and stay addable",
    { tag: ["@release", "@components", "@workspace"] },
    async ({ page }) => {
      await openBlankFlow(page);
      await searchPalette(page, "slack");
      const { trigger, action } = slackRows(page);
      await expect(trigger).toBeVisible({ timeout: TIMEOUTS.standard });

      // The trigger keeps its lightning icon as its only trigger marker; the
      // plug says it needs a connection.
      await expect(trigger.getByTestId("sidebar-trigger-icon")).toBeVisible();
      await expect(
        trigger.getByTestId("sidebar-connection-hint-icon"),
      ).toBeVisible();
      await expect(
        action.getByTestId("sidebar-connection-hint-icon"),
      ).toBeVisible();
      await expect(action.getByTestId("sidebar-trigger-icon")).toHaveCount(0);

      // A keyboard user hears the hint on the focusable row, which stays
      // enabled. The row is the div; the "+" button beside it shares its name.
      const actionButton = action.locator('div[role="button"]').first();
      await expect(actionButton).toHaveAccessibleName(
        "Add Send Message (as user) to canvas",
      );
      await actionButton.focus();
      await expect(actionButton).toBeFocused();
      await expect(actionButton).toHaveAccessibleDescription(NEEDS_SLACK);
      await expect(actionButton).not.toHaveAttribute("aria-disabled", "true");
      await page.runA11yScan("sidebar-slack-needs-connection");

      // Neither hint blocks placement: add the trigger, then the action.
      const nodes = page.locator(".react-flow__node");
      await trigger.hover();
      await trigger
        .getByTestId("add-component-button-slack:-on-message")
        .click();
      await expect(nodes).toHaveCount(1);
      await action.hover();
      await action
        .getByTestId("add-component-button-slack:-send-message-(as-user)")
        .click();
      await expect(nodes).toHaveCount(2);
    },
  );

  test(
    "a provider the organization turned off is listed with its reason and cannot be added",
    { tag: ["@release", "@components", "@workspace"] },
    async ({ page }) => {
      await openBlankFlow(page);
      await searchPalette(page, "jira");

      const entry = page.getByTestId("restricted-integration-jira");
      await expect(entry).toBeVisible({ timeout: TIMEOUTS.standard });
      await expect(entry).toContainText("Jira Cloud");
      await expect(entry).toHaveAttribute("aria-disabled", "true");
      await expect(entry).not.toHaveAttribute("draggable", "true");

      await entry.focus();
      await expect(entry).toBeFocused();
      await expect(entry).toHaveAccessibleDescription(JIRA_TURNED_OFF);
      await page.keyboard.press("Enter");
      await expect(page.locator(".react-flow__node")).toHaveCount(0);
      await page.runA11yScan("sidebar-restricted-integration");
    },
  );

  test(
    "Add connection on an empty Slack field opens the dialog over the canvas",
    { tag: ["@release", "@components", "@workspace"] },
    async ({ page }) => {
      await openBlankFlow(page);
      await searchPalette(page, "slack");
      const { action } = slackRows(page);
      await expect(action).toBeVisible({ timeout: TIMEOUTS.standard });
      await action.hover();
      await action
        .getByTestId("add-component-button-slack:-send-message-(as-user)")
        .click();
      await adjustScreenView(page);

      const node = page.locator(".react-flow__node");
      await expect(node).toHaveCount(1);
      const add = node.locator('[data-testid^="add-connection-inline-"]');
      await expect(add).toBeVisible({ timeout: TIMEOUTS.standard });
      await expect(add).toHaveText("Add connection");
      await page.runA11yScan("canvas-connection-field-add-connection");

      await add.click();
      const dialog = page.getByRole("dialog", { name: "Add connection" });
      await expect(dialog).toBeVisible();
      await expect(page.locator(".react-flow__node")).toHaveCount(1);

      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      await expect(add).toBeFocused();
      await expect(page.locator(".react-flow__node")).toHaveCount(1);
    },
  );
});
