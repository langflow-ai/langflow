import type { BrowserContext, Cookie, Page } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { createActiveUserViaApi } from "../../utils/auth/manage-users-via-api";

type NavigationRequest = { id: string; status: string };

// Every signed-in tab in view of the same user may take a request, and parallel
// workers share the default user, so this file runs in one worker as a user of
// its own. Sign-in is rate limited, so that user signs in once for the file.
test.describe.configure({ mode: "serial" });
let ownSession: Cookie[] = [];

// Asks for a page the way an outside agent does through the Langflow API.
async function askToOpen(
  page: Page,
  body: { page: string; flow_id?: string },
): Promise<NavigationRequest> {
  const created = await page.evaluate(async (payload) => {
    const response = await fetch("/api/v1/flows/events/navigation", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    return { status: response.status, body: await response.json() };
  }, body);
  expect(created.status).toBe(201);
  return created.body as NavigationRequest;
}

async function requestStatus(page: Page, id: string): Promise<string> {
  return page.evaluate(async (requestId) => {
    const response = await fetch(
      `/api/v1/flows/events/navigation/${requestId}`,
      { headers: {} },
    );
    return (await response.json()).status as string;
  }, id);
}

async function whoAmI(page: Page): Promise<string> {
  return page.evaluate(async () => {
    const response = await fetch("/api/v1/users/whoami", { headers: {} });
    return (await response.json()).username as string;
  });
}

async function openMainPage(
  page: Page,
  context: BrowserContext,
): Promise<void> {
  if (ownSession.length === 0) {
    expect((await page.request.get("/api/v1/auto_login")).ok()).toBeTruthy();
    const username = `agent-navigation-${Date.now()}`;
    const password = `pw-${Math.random().toString(36).slice(2)}`;
    await createActiveUserViaApi(page, { username, password });
    const login = await page.request.post("/api/v1/login", {
      form: { username, password },
    });
    expect(login.ok()).toBeTruthy();
    ownSession = await context.cookies();
  } else {
    await context.addCookies(ownSession);
  }
  // The app would otherwise sign the tab back in as the default user.
  await context.route("**/api/v1/auto_login", (route) =>
    route.fulfill({
      status: 403,
      contentType: "application/json",
      body: JSON.stringify({
        detail: { message: "Auto login is disabled.", auto_login: false },
      }),
    }),
  );
  await page.goto("/flows");
  await page.waitForSelector('[data-testid="mainpage_title"]', {
    timeout: 30000,
  });
}

test(
  "should open the page an agent asks for",
  { tag: ["@release", "@workspace"] },
  async ({ page, context }) => {
    await openMainPage(page, context);

    const request = await askToOpen(page, { page: "model_providers" });

    await expect(page).toHaveURL(/\/settings\/model-providers$/, {
      timeout: 15000,
    });
    await expect(page.getByText("The agent opened this page")).toBeVisible();
    await expect
      .poll(() => requestStatus(page, request.id), { timeout: 10000 })
      .toBe("opened");
    await page.runA11yScan("agent-opened-model-providers");
  },
);

test(
  "should move between pages as the agent asks",
  { tag: ["@release", "@workspace"] },
  async ({ page, context }) => {
    await openMainPage(page, context);

    const pages: [string, RegExp][] = [
      ["settings", /\/settings\/general$/],
      ["api_keys", /\/settings\/api-keys$/],
      ["global_variables", /\/settings\/global-variables$/],
      ["mcp_servers", /\/settings\/mcp-servers$/],
      ["flows", /\/flows$/],
    ];
    for (const [name, url] of pages) {
      await askToOpen(page, { page: name });
      await expect(page).toHaveURL(url, { timeout: 15000 });
    }
  },
);

test(
  "should open a flow the agent names on the canvas",
  { tag: ["@release", "@workspace"] },
  async ({ page, context }) => {
    await openMainPage(page, context);
    const flowId = await page.evaluate(async () => {
      const response = await fetch("/api/v1/flows/", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: "Agent navigation flow", data: {} }),
      });
      return (await response.json()).id as string;
    });

    await askToOpen(page, { page: "flow", flow_id: flowId });

    await expect(page).toHaveURL(new RegExp(`/flow/${flowId}`), {
      timeout: 15000,
    });
    await page.waitForSelector('[data-testid="sidebar-search-input"]', {
      timeout: 30000,
    });
  },
);

test(
  "should open the page in one tab only",
  { tag: ["@release", "@workspace"] },
  async ({ page, context }) => {
    await openMainPage(page, context);
    const second = await context.newPage();
    await second.goto("/flows");
    await second.waitForSelector('[data-testid="mainpage_title"]', {
      timeout: 30000,
    });
    expect(await whoAmI(second)).toBe(await whoAmI(page));

    const request = await askToOpen(page, { page: "shortcuts" });
    await expect
      .poll(() => requestStatus(page, request.id), { timeout: 15000 })
      .toBe("opened");
    // Both tabs poll every 3 s; one more round shows the other tab left it alone.
    await page.waitForTimeout(4000);

    const opened = [page.url(), second.url()].filter((url) =>
      /\/settings\/shortcuts$/.test(url),
    );
    expect(opened).toHaveLength(1);
  },
);
