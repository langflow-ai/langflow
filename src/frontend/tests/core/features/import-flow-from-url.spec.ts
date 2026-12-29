import type { Page } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";
import { TIMEOUTS } from "../../utils/constants/timeouts";

const TRUSTED_FLOW_URL = "https://docs.langflow.org/files/import-by-link.json";
const FLOW_NAME = "Imported by link";

const importLink = (url: string) => `/import?url=${encodeURIComponent(url)}`;

// The source is mocked so the test never depends on the published docs site.
async function serveFlow(page: Page, url: string, body: unknown) {
  const requests: string[] = [];
  await page.route(url, async (route) => {
    requests.push(route.request().url());
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      headers: { "access-control-allow-origin": "*" },
      body: JSON.stringify(body),
    });
  });
  return requests;
}

test(
  "a trusted link imports the flow only after confirmation",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    await awaitBootstrapTest(page, { skipModal: true });
    const created: string[] = [];
    page.on("response", async (response) => {
      const request = response.request();
      if (
        request.method() === "POST" &&
        new URL(response.url()).pathname === "/api/v1/flows/" &&
        response.ok()
      ) {
        created.push((await response.json()).id);
      }
    });
    await serveFlow(page, TRUSTED_FLOW_URL, {
      name: FLOW_NAME,
      description: "",
      data: { nodes: [], edges: [], viewport: { x: 0, y: 0, zoom: 1 } },
    });

    try {
      await page.goto(importLink(TRUSTED_FLOW_URL));

      await expect(page.getByTestId("import-flow-name")).toHaveText(FLOW_NAME);
      await expect(page.getByTestId("import-flow-source")).toHaveText(
        TRUSTED_FLOW_URL,
      );
      expect(created).toEqual([]);

      await page.getByTestId("import-flow-confirm").click();

      await expect(page).toHaveURL(/\/flow\//, { timeout: TIMEOUTS.standard });
      expect(created).toHaveLength(1);
      expect(page.url()).toContain(`/flow/${created[0]}`);
      const flow = await page.request.get(`/api/v1/flows/${created[0]}`);
      expect((await flow.json()).name).toContain(FLOW_NAME);
    } finally {
      for (const id of created) {
        await page.request.delete(`/api/v1/flows/${id}`);
      }
    }
  },
);

test(
  "a link to an untrusted source is refused without requesting it",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    await awaitBootstrapTest(page, { skipModal: true });
    const untrustedUrl = "https://flows.example.com/flow.json";
    const requests = await serveFlow(page, untrustedUrl, {
      name: FLOW_NAME,
      description: "",
      data: { nodes: [], edges: [] },
    });

    await page.goto(importLink(untrustedUrl));

    await expect(page.getByTestId("import-flow-error")).toBeVisible();
    await expect(page.getByTestId("import-flow-confirm")).toHaveCount(0);
    await expect(page.getByText(FLOW_NAME)).toHaveCount(0);
    expect(requests).toEqual([]);
  },
);
