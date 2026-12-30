import type { Page } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { mockVoiceProvider } from "../../utils/fake-voice-provider";

test.use({
  permissions: ["microphone"],
  // Headless browsers cannot resolve the .local names that stand in for local addresses.
  launchOptions: { args: ["--disable-features=WebRtcHideLocalIpsWithMdns"] },
});

const FLOWS = "/api/v1/flows/";

async function open(
  page: Page,
  {
    path = "/",
    model = "gpt-live-1.2",
  }: { path?: string; model?: string | null } = {},
) {
  // The flag and the enabled model are the server's to decide; backend tests cover both.
  await page.route("**/api/v1/config", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), voice_controll: true },
    });
  });
  await page.route("**/api/v1/voice-control/status", (route) =>
    route.fulfill({ json: { model } }),
  );
  const provider = await mockVoiceProvider(page);
  await page.goto(path);
  return provider;
}

async function wake(page: Page) {
  await page.getByTestId("voice-control-orb").click();
  await expect(orb(page)).toHaveAttribute("data-status", "live", {
    timeout: 15_000,
  });
}

const orb = (page: Page) => page.getByTestId("voice-control-orb");

async function createFlow(page: Page, name: string): Promise<string> {
  const response = await page.request.post(FLOWS, {
    data: { name, data: { nodes: [], edges: [] } },
  });
  return (await response.json()).id;
}

test.describe("voice assistant", { tag: ["@release", "@workspace"] }, () => {
  test("stays out of the page until a voice model is on", async ({ page }) => {
    await open(page, { model: null });
    await expect(page.getByTestId("mainpage_title").first()).toBeVisible();
    await expect(page.getByTestId("voice-control")).toHaveCount(0);
  });

  test("wakes, answers, sleeps after five quiet seconds and remembers", async ({
    page,
  }) => {
    const provider = await open(page);
    await expect(orb(page)).toHaveAttribute("aria-pressed", "false");
    await wake(page);
    await expect(orb(page)).toHaveAttribute("aria-pressed", "true");

    await provider.hears("Open my settings");
    await provider.says("On it.");
    await page.waitForTimeout(3000);
    await expect(orb(page)).toHaveAttribute("aria-pressed", "true");
    await expect(orb(page)).toHaveAttribute("aria-pressed", "false", {
      timeout: 4000,
    });
    expect((await provider.received()).at(-1)?.type).toBe("session.close");

    await wake(page);
    expect(provider.sessions[1].history).toEqual([
      { role: "user", text: "Open my settings" },
      { role: "assistant", text: "On it." },
    ]);
  });

  test("wakes on the phrase and runs what follows it", async ({ page }) => {
    const provider = await open(page);
    await expect(orb(page)).toBeVisible();
    await provider.listening();
    await provider.sayToBrowser("so we ship it on Monday");
    await page.waitForTimeout(300);
    expect(provider.sessions).toHaveLength(0);

    await provider.sayToBrowser("Hey assistant, open the settings");
    await expect
      .poll(async () => JSON.stringify(await provider.received()))
      .toContain("open the settings");
    expect(provider.sessions).toHaveLength(1);
  });

  test("stays hidden after the X until the header brings it back", async ({
    page,
  }) => {
    await open(page);
    await orb(page).hover();
    await page.getByTestId("voice-control-hide").click();
    await expect(page.getByTestId("voice-control")).toHaveCount(0);
    await page.reload();
    const show = page.getByTestId("voice-control-show");
    await expect(show).toBeVisible();
    await expect(orb(page)).toHaveCount(0);
    await show.press("Enter");
    await expect(show).toHaveCount(0);
    await expect(orb(page)).toBeFocused();
    await page.reload();
    await expect(orb(page)).toBeVisible();
  });

  test("introduces itself once", async ({ page }) => {
    await open(page);
    const hint = page.getByTestId("voice-control-hint");
    await expect(hint).toBeVisible();
    await page.runA11yScan?.("voice assistant hint");
    await page.getByTestId("voice-control-hint-dismiss").click();
    await expect(hint).toHaveCount(0);
    await page.reload();
    await expect(orb(page)).toBeVisible();
    await page.waitForTimeout(3000);
    await expect(hint).toHaveCount(0);
  });

  test("opens pages, reads the screen and works a control", async ({
    page,
  }) => {
    const provider = await open(page);
    await wake(page);
    const [opened] = await provider.callTools([
      { name: "go_to_page", args: { page: "global_variables" } },
    ]);
    expect(opened).toEqual({ opened: "global_variables" });
    await expect(page).toHaveURL(/global-variables/);

    const add = page.getByTestId("api-key-button-store");
    await expect(add).toBeVisible();
    const [seen] = await provider.callTools([{ name: "look_at_screen" }]);
    const controls = seen.controls as string[];
    const name = (await add.textContent())?.trim() ?? "";
    const ref = controls.find((line) => line.includes(name))?.split(" ")[0];
    const [clicked] = await provider.callTools([
      { name: "click", args: { ref } },
    ]);
    expect(clicked.clicked).toBe(true);
    await expect(page.getByRole("dialog")).toBeVisible();
    await provider.finish();
    await expect(page.getByTestId("voice-control-cursor")).toHaveCount(0);
  });

  test("builds a flow on the canvas, undoes it, and saves nothing twice", async ({
    page,
  }) => {
    const provider = await open(page);
    await wake(page);
    const [created, added] = await provider.callTools(
      [
        { name: "create_flow", args: { name: `Voice ${Date.now()}` } },
        { name: "add_component", args: { component_type: "ChatInput" } },
      ],
      { timeout: 30_000 },
    );
    expect(created).toMatchObject({ opened: "flow" });
    expect(added.error).toBeUndefined();
    await expect(page).toHaveURL(/\/flow\//);
    const nodes = page.locator(".react-flow__node");
    await expect(nodes).toHaveCount(1);

    const [undone] = await provider.callTools([
      { name: "canvas", args: { action: "undo" } },
    ]);
    expect(undone).toEqual({ status: "done", components: 0 });
    await expect(nodes).toHaveCount(0);
  });

  test("goes on in a flow that loads slowly after its own click", async ({
    page,
  }) => {
    const provider = await open(page);
    await expect(page.getByTestId("mainpage_title").first()).toBeVisible();
    const name = `Slow ${Date.now()}`;
    const flowId = await createFlow(page, name);
    await page.reload();
    await page.route(`**/api/v1/flows/${flowId}`, async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      await route.continue();
    });
    await expect(page.getByText(name).first()).toBeVisible();
    await wake(page);
    const [seen] = await provider.callTools([{ name: "look_at_screen" }]);
    const ref = (seen.controls as string[])
      .find((line) => line.includes(name))
      ?.split(" ")[0];
    const [clicked, , added, focused] = await provider.callTools(
      [
        { name: "click", args: { ref } },
        { name: "look_at_screen" },
        { name: "add_component", args: { component_type: "ChatInput" } },
        { name: "canvas", args: { action: "fit_view" } },
      ],
      { timeout: 30_000 },
    );
    expect(clicked).toMatchObject({ clicked: true });
    expect(clicked.note).toBeUndefined();
    expect(added.error).toBeUndefined();
    expect(focused).toEqual({ status: "done" });
    await expect(page.locator(".react-flow__node")).toHaveCount(1);
  });

  test("deletes a flow only after the person confirms", async ({ page }) => {
    const provider = await open(page);
    await expect(page.getByTestId("mainpage_title").first()).toBeVisible();
    const name = `Keep ${Date.now()}`;
    const flowId = await createFlow(page, name);
    await wake(page);
    const args = { flow_id: flowId };

    const [asked] = await provider.callTools([{ name: "delete_flow", args }]);
    expect(asked.status).toBe("waiting_for_review");
    await expect(page.getByTestId("voice-control-review")).toContainText(name);
    const [selfApproved] = await provider.callTools([
      { name: "answer_review", args: { approve: true } },
    ]);
    expect(selfApproved.error).toContain("has not answered");
    const other = { flow_id: await createFlow(page, `Other ${Date.now()}`) };
    const [second] = await provider.callTools([
      { name: "delete_flow", args: other },
    ]);
    expect(second.error).toContain("Another review");
    await expect(page.getByTestId("voice-control-review")).toContainText(name);
    await expect(page.getByTestId("voice-control-decline")).toBeFocused();
    await page.getByTestId("voice-control-decline").click();
    await expect(page.getByTestId("voice-control-review")).toHaveCount(0);
    expect((await page.request.get(FLOWS + flowId)).status()).toBe(200);

    await provider.callTools([{ name: "delete_flow", args }]);
    await provider.hears("yes, delete it");
    const [deleted] = await provider.callTools([
      { name: "answer_review", args: { approve: true } },
    ]);
    expect(deleted.error).toBeUndefined();
    expect((await page.request.get(FLOWS + flowId)).status()).toBe(404);
  });

  test("stops the work on Escape twice and refuses the rest of it", async ({
    page,
  }) => {
    const provider = await open(page);
    await wake(page);
    await provider.callTools([{ name: "look_at_screen" }]);
    await page.keyboard.press("Escape");
    await page.keyboard.press("Escape");
    const [late] = await provider.callTools([
      { name: "go_to_page", args: { page: "settings" } },
    ]);
    expect(late.stopped).toBe(true);
    await expect(page).not.toHaveURL(/settings/);
    await provider.finish();
    const [next] = await provider.callTools(
      [{ name: "go_to_page", args: { page: "settings" } }],
      { delegation: "d2" },
    );
    expect(next).toEqual({ opened: "settings" });
  });

  test("survives fast clicks and a lost connection", async ({ page }) => {
    const provider = await open(page);
    for (let click = 0; click < 9; click += 1) await orb(page).click();
    await expect(orb(page)).toHaveAttribute("data-status", "live");
    await provider.hangUp();
    await expect(page.getByTestId("voice-control-error")).toBeVisible({
      timeout: 15_000,
    });
    await wake(page);
  });

  test("keeps one conversation across two windows", async ({ page }) => {
    await open(page);
    await wake(page);
    const other = await page.context().newPage();
    await open(other);
    await wake(other);
    await expect(orb(page)).toHaveAttribute("data-status", "idle");
    await other.close();
  });

  test("has no accessibility violations asleep or awake", async ({ page }) => {
    const provider = await open(page);
    await expect(orb(page)).toBeVisible();
    await page.runA11yScan?.("voice assistant asleep");
    await wake(page);
    await provider.callTools([
      {
        name: "delete_flow",
        args: { flow_id: await createFlow(page, `A11y ${Date.now()}`) },
      },
    ]);
    await expect(page.getByTestId("voice-control-review")).toBeVisible();
    await page.runA11yScan?.("voice assistant awake");
  });
});
