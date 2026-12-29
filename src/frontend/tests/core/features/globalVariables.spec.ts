import { expect, test } from "../../fixtures";
import { adjustScreenView } from "../../utils/adjust-screen-view";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";
import { TEXTS } from "../../utils/constants/texts";
import { skipIfComponentUnavailable } from "../../utils/skip-if-component-unavailable";

// A variable made from a field's menu becomes that field's default, so a leftover one
// fills the Input field of every new OpenAI node, including this test's retry.
const createdVariableNames: string[] = [];

test.afterEach(async ({ page }) => {
  const names = createdVariableNames.splice(0);
  if (names.length === 0) return;
  const response = await page.request.get("/api/v1/variables/");
  expect.soft(response.ok()).toBeTruthy();
  if (!response.ok()) return;
  const variables = (await response.json()) as { id: string; name: string }[];
  for (const variable of variables.filter(({ name }) => names.includes(name))) {
    const deleted = await page.request.delete(
      `/api/v1/variables/${variable.id}`,
    );
    expect.soft(deleted.ok()).toBeTruthy();
  }
});

test(
  "user must be able to save or delete a global variable",
  { tag: ["@release", "@workspace", "@api"] },
  async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await awaitBootstrapTest(page);

    await page.waitForSelector('[data-testid="blank-flow"]', {
      timeout: 30000,
    });
    await page.getByTestId("blank-flow").click();
    await page.getByTestId("sidebar-search-input").click();
    await page
      .getByTestId("sidebar-search-input")
      .fill(TEXTS.providerOpenAiSearch);

    await skipIfComponentUnavailable(
      page.getByTestId("openaiOpenAI"),
      "OpenAI",
    );

    await page
      .getByTestId("openaiOpenAI")
      .hover()
      .then(async () => {
        await page.getByTestId("add-component-button-openai").last().click();
      });

    await adjustScreenView(page, { numberOfZoomOut: 2 });

    const genericName = Math.random().toString();
    const credentialName = Math.random().toString();
    createdVariableNames.push(genericName, credentialName);

    await page.getByText("OpenAI", { exact: true }).last().click();

    await page.getByTestId("icon-Globe").nth(0).click();
    await page.getByText("Add New Variable", { exact: true }).click();
    await page
      .getByPlaceholder(TEXTS.placeholderVariableName)
      .fill(genericName);
    await page.getByText("Generic", { exact: true }).first().isVisible();
    await page
      .getByPlaceholder("Enter a value for the variable...")
      .fill("This is a test of generic variable value");
    await page.getByText("Save Variable", { exact: true }).click();
    // The saved variable is also listed in the open menu, so look for it in the field.
    await expect(
      page
        .getByTestId("anchor-popover-anchor-input-input_value")
        .getByText(genericName, { exact: true }),
    ).toBeVisible();

    await page.getByText("Add New Variable", { exact: true }).click();
    await page
      .getByPlaceholder(TEXTS.placeholderVariableName)
      .fill(credentialName);
    await page.getByTestId("credential-tab").click();
    await page
      .getByPlaceholder("Enter a value for the variable...")
      .fill("This is a test of credential variable value");
    await page.getByText("Save Variable", { exact: true }).click();
    expect(page.getByText(credentialName, { exact: true })).not.toBeNull();
    await page.getByText(credentialName, { exact: true }).isVisible();

    await page
      .getByText(credentialName, { exact: true })
      .hover()
      .then(async () => {
        await page.getByTestId("icon-Trash2").last().click();
        await page.getByText(TEXTS.delete, { exact: true }).nth(1).click();
      });
  },
);
