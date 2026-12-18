import { readFile } from "node:fs/promises";
import path from "node:path";
import type { Page } from "@playwright/test";
import type {
  RepairPreview,
  ReportDetail,
} from "../../src/controllers/API/queries/upgrade-reports";
import { report as reportFixture } from "../../src/pages/SettingsPage/pages/UpgradeReportsPage/__tests__/fixture";
import type { APIClassType } from "../../src/types/api";
import { expect, test } from "../fixtures";
import { awaitBootstrapTest } from "../utils/await-bootstrap-test";
import { TIMEOUTS } from "../utils/constants/timeouts";

// Run only against an isolated backend. This journey enables shared maintenance.
const routePath = "/settings/upgrade-reports";

// Auto-login returns its tokens only as cookies, which land on the page's context.
async function autoLoginHeaders(page: Page) {
  const login = await page.request.get("/api/v1/auto_login");
  expect(login.ok()).toBeTruthy();
  const cookies = await page.context().cookies();
  const token = cookies.find(({ name }) => name === "access_token_lf")?.value;
  expect(token).toBeTruthy();
  return { Authorization: `Bearer ${token}` };
}

test(
  "distinguishes report imports and explains running-version history",
  { tag: ["@release", "@database"] },
  async ({ page }) => {
    const report = structuredClone(reportFixture);
    const generated = new Date(
      Date.now() - 14 * 24 * 60 * 60 * 1000,
    ).toISOString();
    report.generated_at = generated;
    report.document.generated_at = generated;
    report.created_at = new Date().toISOString();
    const flow = report.document.flows[0];
    flow.kind = "flow_version";
    flow.version_number = 2;
    flow.used_by = { deployments: [], triggers: [] };
    flow.usage!.editor.limitations = [
      "usage_is_flow_level_not_version_specific",
    ];
    flow.usage!.serving = structuredClone(flow.usage!.editor);
    report.document.source.identity = {
      kind: "sqlite",
      locator: { path: "/backups/support.db" },
      sha256: "b".repeat(64),
    };
    const another = { ...report, id: "ba9a4c6e-c2d1-4810-a792-48c86f591dd9" };
    await page.route("**/api/v1/upgrade-reports**", async (route) => {
      const pathname = new URL(route.request().url()).pathname;
      await route.fulfill({
        json: pathname.endsWith("/repairs")
          ? { items: [], total: 0 }
          : pathname.endsWith(report.id)
            ? report
            : pathname.endsWith(another.id)
              ? another
              : {
                  items: [report, another].map((item) => ({
                    ...item,
                    source_database: "/backups/support.db",
                    incomplete: true,
                  })),
                  total: 2,
                  offset: 0,
                  limit: 20,
                },
      });
    });
    await awaitBootstrapTest(page, { skipModal: true, seedFlowIfEmpty: false });
    await page.goto(routePath);
    const history = page.getByLabel("Choose a report");
    // This is the suite's first test, so it pays for the cold dev server. The
    // full reload re-runs auto-login before the history request goes out,
    // which can outlast the 5s default on a slow runner.
    await expect(history.locator("option:not([disabled])")).toHaveCount(2, {
      timeout: TIMEOUTS.standard,
    });
    const imports = await history
      .locator("option:not([disabled])")
      .allTextContents();
    expect(imports[0]).not.toBe(imports[1]);
    expect(imports[0]).toContain("support.db · Assessment incomplete");
    expect(imports[0]).toContain(report.id);
    expect(imports[1]).toContain(another.id);
    await expect(page.getByText(/2 weeks ago/)).toBeVisible({
      timeout: TIMEOUTS.standard,
    });
    await page
      .getByText("Usage, deployments, and findings", { exact: true })
      .click();
    await expect(
      page.getByText("Counts cover the flow, not this specific version."),
    ).toHaveCount(2);
    await expect(page.getByText(/Retained runs 0/)).toHaveCount(2);
    await expect(
      page.getByText(/Execution history is unavailable/),
    ).toHaveCount(0);
    await expect(
      page.getByText("Deployments and triggers None", { exact: true }),
    ).toBeVisible({ timeout: TIMEOUTS.standard });
    await page.setViewportSize({ width: 320, height: 800 });
    const search = page.getByRole("textbox", { name: /Search names/ });
    const filter = page.getByLabel("Filter by result");
    await search.focus();
    await page.keyboard.press("Tab");
    await expect(filter).toBeFocused();
    const settingsNavigation = page.getByTestId("settings-mobile-navigation");
    await expect(settingsNavigation).toBeVisible();
    await expect(settingsNavigation).toHaveAccessibleName(
      "Settings navigation",
    );
    const searchBox = await search.boundingBox();
    const filterBox = await filter.boundingBox();
    expect(searchBox!.width).toBeGreaterThan(140);
    expect(searchBox!.y + searchBox!.height).toBeLessThan(filterBox!.y);
    await page.screenshot({
      path: test.info().outputPath("upgrade-report-320.png"),
      fullPage: true,
    });
    await page.setViewportSize({ width: 1280, height: 900 });
    await page
      .getByTestId("settings-content-scroll")
      .evaluate((element) => element.scrollTo(0, 0));
    await page.screenshot({
      path: test.info().outputPath("upgrade-report-qa-details.png"),
      fullPage: true,
    });
  },
);

test(
  "restores a playground draft when maintenance refuses the send",
  { tag: ["@release", "@workspace", "@api"] },
  async ({ page }) => {
    const headers = await autoLoginHeaders(page);
    const index: { entries: [string, Record<string, APIClassType>][] } =
      JSON.parse(
        await readFile(
          path.resolve(
            __dirname,
            "../../../lfx/src/lfx/_assets/component_index.json",
          ),
          "utf8",
        ),
      );
    const chatInput = index.entries.find(
      ([name]) => name === "input_output",
    )?.[1].ChatInput;
    if (!chatInput)
      throw new Error("Chat Input is missing from the component index");
    const created = await page.request.post("/api/v1/flows/", {
      headers,
      data: {
        name: `Maintenance chat QA ${Date.now()}`,
        data: {
          nodes: [
            {
              id: "ChatInput-maintenance-qa",
              type: "genericNode",
              position: { x: 0, y: 0 },
              data: {
                id: "ChatInput-maintenance-qa",
                type: "ChatInput",
                node: chatInput,
              },
            },
          ],
          edges: [],
        },
      },
    });
    expect(created.ok()).toBeTruthy();
    const flow = await created.json();
    try {
      await awaitBootstrapTest(page, {
        skipModal: true,
        seedFlowIfEmpty: false,
      });
      await page.goto(`/flow/${flow.id}`);
      await page
        .getByRole("button", { name: "Playground", exact: true })
        .click();
      const input = page.getByTestId("input-chat-playground").last();
      await expect(input).toBeVisible({ timeout: TIMEOUTS.standard });
      page.expectServerError({
        method: "POST",
        path: "/api/v2/workflows",
        status: 503,
        count: 1,
      });
      await page.route("**/api/v2/workflows", (route) =>
        route.fulfill({
          status: 503,
          json: { detail: "This instance is in maintenance mode." },
        }),
      );
      const message = "Keep my unsent maintenance draft";
      await input.fill(message);
      const refused = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v2/workflows") &&
          response.status() === 503,
      );
      await input.press("Enter");
      await refused;
      await expect(input).toHaveValue(message);
      await expect(
        page.getByTestId(`chat-message-User-${message}`),
      ).toHaveCount(0);
      await expect(
        page.getByText("Workflow run failed", { exact: true }),
      ).toBeVisible({ timeout: TIMEOUTS.standard });
      await expect(
        page.getByText(/This instance is in maintenance mode/).first(),
      ).toBeVisible({ timeout: TIMEOUTS.standard });
      await page.screenshot({
        path: test.info().outputPath("playground-maintenance-refusal.png"),
        fullPage: true,
        animations: "disabled",
      });
    } finally {
      await page.goto(routePath);
      expect(
        (
          await page.request.delete(`/api/v1/flows/${flow.id}`, { headers })
        ).ok(),
      ).toBeTruthy();
    }
  },
);

test(
  "repairs a stored flow through the real report workflow",
  { tag: ["@release", "@database"] },
  async ({ page }) => {
    const headers = await autoLoginHeaders(page);
    const index: { entries: [string, Record<string, APIClassType>][] } =
      JSON.parse(
        await readFile(
          path.resolve(
            __dirname,
            "../../../lfx/src/lfx/_assets/component_index.json",
          ),
          "utf8",
        ),
      );
    const current = index.entries.find(([name]) => name === "input_output")?.[1]
      .ChatInput;
    if (!current)
      throw new Error("Chat Input is missing from the component index");
    const saved = structuredClone(current);
    saved.template.code.value += "\n# Previous installed component revision\n";
    saved.template.input_value.value = "Keep this saved input";
    const graph = {
      nodes: [
        {
          id: "ChatInput-upgrade-qa",
          type: "genericNode",
          position: { x: 0, y: 0 },
          data: { id: "ChatInput-upgrade-qa", type: "ChatInput", node: saved },
        },
      ],
      edges: [],
    };
    const created = await page.request.post("/api/v1/flows/", {
      headers,
      data: { name: `Upgrade QA ${Date.now()}`, data: graph },
    });
    expect(created.ok()).toBeTruthy();
    const flow = await created.json();
    try {
      await awaitBootstrapTest(page, {
        skipModal: true,
        seedFlowIfEmpty: false,
      });
      const document: ReportDetail["document"] = JSON.parse(
        await readFile(
          path.resolve(
            __dirname,
            "../../../backend/tests/unit/api/v1/fixtures/upgrade-report-v1.json",
          ),
          "utf8",
        ),
      );
      document.generated_at = new Date().toISOString();
      document.summary.flows = { ok: 0, warn: 1, fail: 0 };
      document.errors = [];
      document.flows = [
        {
          ...document.flows[0],
          id: flow.id,
          flow_id: flow.id,
          name: flow.name,
          status: "warn",
        },
      ];
      await page.goto(routePath);
      await page
        .getByRole("button", { name: "Import report", exact: true })
        .click();
      await page.getByLabel("Checker report file").setInputFiles({
        name: "real-repair-report.json",
        mimeType: "application/json",
        buffer: Buffer.from(JSON.stringify(document)),
      });
      const imported = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/upgrade-reports") &&
          response.request().method() === "POST",
      );
      await page
        .getByRole("dialog")
        .getByRole("button", { name: "Import report", exact: true })
        .click();
      const importedResponse = await imported;
      expect(importedResponse.ok(), await importedResponse.text()).toBeTruthy();
      await expect(
        page.getByRole("heading", {
          name: "Review required before upgrading",
          exact: true,
        }),
      ).toBeVisible();
      await page
        .getByText("Manage maintenance from the terminal", { exact: true })
        .click();
      await expect(
        page.getByRole("link", { name: "Maintenance instructions" }),
      ).toHaveAttribute("href", "https://docs.langflow.org/maintenance-mode");
      const maintenanceCommands = page.locator("code").filter({
        hasText: "langflow maintenance on",
      });
      await expect(maintenanceCommands).toContainText(
        'langflow maintenance on --reason "Flow upgrade"',
      );
      await expect(maintenanceCommands).toContainText(
        "langflow maintenance status",
      );
      await maintenanceCommands.scrollIntoViewIfNeeded();
      await page.screenshot({
        path: test.info().outputPath("upgrade-report-maintenance-guidance.png"),
        fullPage: true,
      });
      await page
        .getByText("Manage maintenance from the terminal", { exact: true })
        .click();
      await page
        .getByRole("checkbox", { name: `Select ${flow.name} for preview` })
        .check();
      await page
        .getByRole("button", { name: "Preview selected updates" })
        .click();
      const apply = page.getByRole("button", {
        name: "Apply 1 reviewed update",
      });
      await expect(apply).toBeDisabled({ timeout: TIMEOUTS.standard });
      await expect(
        page.getByText(/Preview complete. No flows have changed/),
      ).toBeVisible();
      const unchanged = await page.request.get(`/api/v1/flows/${flow.id}`, {
        headers,
      });
      expect((await unchanged.json()).data).toEqual(graph);
      await page.setViewportSize({ width: 320, height: 800 });
      const toggle = page.getByRole("button", { name: "Enable maintenance" });
      await toggle.focus();
      await toggle.press("Enter");
      const enableDialog = page.getByRole("dialog", {
        name: "Enable database maintenance?",
      });
      const bounds = await enableDialog.boundingBox();
      expect(bounds).toBeTruthy();
      expect(bounds!.x).toBeGreaterThanOrEqual(0);
      expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(320);
      await page.runA11yScan("upgrade-maintenance-dialog-320");
      await page.screenshot({
        path: test.info().outputPath("upgrade-maintenance-dialog-320.png"),
      });
      await enableDialog
        .getByLabel("Reason (optional)")
        .fill("Disposable upgrade workflow test");
      await enableDialog
        .getByRole("button", { name: "Enable maintenance" })
        .click();
      await expect(enableDialog).toBeHidden();
      await expect(
        page.getByText("Maintenance requirements met", { exact: true }),
      ).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Disable maintenance" }),
      ).toBeFocused();
      await page.setViewportSize({ width: 1280, height: 900 });
      await page
        .getByRole("checkbox", { name: /I reviewed this 1 update/ })
        .check();
      await expect(apply).toBeEnabled({ timeout: TIMEOUTS.standard });
      await page.runA11yScan("upgrade-reports-real-preview");
      const appliedResponse = page.waitForResponse(
        "**/api/v1/upgrade-repairs/apply",
      );
      await apply.click();
      const applied = (await (await appliedResponse).json()) as RepairPreview;
      expect(applied.results).toHaveLength(1);
      expect(applied.results[0].status).toBe("updated");
      const recoveryId = applied.results[0].recovery_version_id;
      expect(recoveryId).toBeTruthy();
      await expect(
        page.getByRole("list", { name: "Update results" }).getByRole("link", {
          name: `Review protected recovery version for ${flow.name}`,
          exact: true,
        }),
      ).toBeVisible({ timeout: TIMEOUTS.standard });
      const updated = await page.request.get(`/api/v1/flows/${flow.id}`, {
        headers,
      });
      const updatedFlow = await updated.json();
      const updatedGraph = updatedFlow.data;
      expect(updatedGraph.nodes[0].data.node.template.input_value.value).toBe(
        "Keep this saved input",
      );
      expect(updatedGraph.nodes[0].data.node.template.code.value).toBe(
        current.template.code.value,
      );
      expect(updatedGraph.edges).toEqual(graph.edges);
      await page.runA11yScan("upgrade-reports-real-updated");
      await page.screenshot({
        path: test.info().outputPath("upgrade-report-real-updated.png"),
        fullPage: true,
      });
      await page.reload();
      await page.getByText("Saved update outcomes", { exact: true }).click();
      await expect(
        page.getByText(/Showing 1 of 1 saved outcomes/),
      ).toBeVisible();
      const history = page.getByRole("group", {
        name: "Saved update outcomes",
      });
      await expect(
        history.getByRole("link", { name: `Open ${flow.name}`, exact: true }),
      ).toHaveAttribute("href", `/flow/${flow.id}`);
      const recoveryLink = history.getByRole("link", {
        name: `Review protected recovery version for ${flow.name}`,
        exact: true,
      });
      await expect(recoveryLink).toHaveAttribute(
        "href",
        `/flow/${flow.id}?version=${recoveryId}`,
      );
      await page.getByRole("button", { name: "Disable maintenance" }).click();
      const disableDialog = page.getByRole("dialog", {
        name: "Disable database maintenance?",
      });
      await disableDialog
        .getByRole("button", { name: "Disable maintenance" })
        .click();
      await expect(disableDialog).toBeHidden();
      await expect(page.getByTestId("changes-paused-notice")).toBeEmpty({
        timeout: 45_000,
      });
      const maintenanceProbe = await page.request.get(
        "/api/v1/maintenance/status",
        { headers },
      );
      expect(maintenanceProbe.ok()).toBeTruthy();
      expect(await maintenanceProbe.json()).toMatchObject({
        maintenance: false,
        migration: false,
        running_jobs: 0,
      });
      await expect(
        page.getByText(
          "Maintenance status could not be verified. Updates are disabled.",
          { exact: true },
        ),
      ).toHaveCount(0);
      await recoveryLink.scrollIntoViewIfNeeded();
      await page.screenshot({
        path: test.info().outputPath("upgrade-report-saved-history.png"),
        fullPage: true,
      });

      const activations: string[] = [];
      page.on("request", (request) => {
        if (
          request.method() === "POST" &&
          request.url().includes(`/versions/${recoveryId}/activate`)
        )
          activations.push(request.url());
      });
      const recoveryPreview = page.waitForResponse(
        (response) =>
          response.request().method() === "GET" &&
          response.url().endsWith(`/flows/${flow.id}/versions/${recoveryId}`),
      );
      await recoveryLink.click();
      const recovery = await (await recoveryPreview).json();
      expect(recovery.data).toEqual(graph);
      expect(recovery.retained).toBe(true);
      expect(recovery.retained_reason).toBe("admin-upgrade-repair");
      await expect(
        page.getByText("Version History", { exact: true }),
      ).toBeVisible();
      await expect(
        page.getByText("(Read-Only)", { exact: true }),
      ).toBeVisible();
      await expect(
        page.getByText(`Previewing ${recovery.version_tag}`, { exact: true }),
      ).toBeVisible();
      await expect(page.getByTestId("div-generic-node")).toHaveCount(1);
      expect(activations).toHaveLength(0);
      const stillRepaired = await page.request.get(`/api/v1/flows/${flow.id}`, {
        headers,
      });
      const unchangedAfterPreview = await stillRepaired.json();
      expect(unchangedAfterPreview.data).toEqual(updatedGraph);
      expect(unchangedAfterPreview.version_token).toBe(
        updatedFlow.version_token,
      );
      await page.screenshot({
        path: test.info().outputPath("upgrade-report-recovery-preview.png"),
        fullPage: true,
      });

      await page.getByRole("button", { name: "Restore", exact: true }).click();
      await expect(
        page.getByLabel("Save current draft before restoring"),
      ).toBeChecked();
      const restoredResponse = page.waitForResponse(
        `**/api/v1/flows/${flow.id}/versions/${recoveryId}/activate*`,
      );
      await page
        .getByRole("button", { name: "Restore", exact: true })
        .last()
        .click();
      const restored = await restoredResponse;
      expect(restored.ok()).toBeTruthy();
      expect(restored.request().headers()["if-match"]).toBe(
        updatedFlow.version_token,
      );
      const restoredFlow = await restored.json();
      expect(restoredFlow.data).toEqual(graph);
      expect(restoredFlow.version_token).not.toBe(updatedFlow.version_token);
      expect(activations).toHaveLength(1);
      const persistedRestore = await page.request.get(
        `/api/v1/flows/${flow.id}`,
        {
          headers,
        },
      );
      expect((await persistedRestore.json()).data).toEqual(graph);
    } finally {
      expect(
        (await page.request.post("/api/v1/maintenance/off", { headers })).ok(),
      ).toBeTruthy();
      expect(
        (
          await page.request.delete(`/api/v1/flows/${flow.id}`, { headers })
        ).ok(),
      ).toBeTruthy();
    }
  },
);

test(
  "shows retirement guidance on the canvas without the Chroma bundle",
  { tag: ["@release", "@database"] },
  async ({ page }) => {
    const headers = await autoLoginHeaders(page);
    const historical = JSON.parse(
      await readFile(
        path.resolve(
          __dirname,
          "../../../lfx/tests/data/component_compat/hard_flows/v1.12.6/chroma_legacy_type.json",
        ),
        "utf8",
      ),
    );
    const chroma = historical.data.nodes.find(
      (node: { data: { type: string } }) => node.data.type === "Chroma",
    );
    const created = await page.request.post("/api/v1/flows/", {
      headers,
      data: {
        name: `Retired Chroma QA ${Date.now()}`,
        data: { nodes: [chroma], edges: [] },
      },
    });
    expect(created.ok()).toBeTruthy();
    const { id } = await created.json();
    try {
      await awaitBootstrapTest(page, {
        skipModal: true,
        seedFlowIfEmpty: false,
      });
      await page.goto(`/flow/${id}`);
      await expect(page.getByTestId("retired-component-bar")).toContainText(
        "Retired in 1.13.0",
        { timeout: TIMEOUTS.standard },
      );
      await expect(
        page.getByRole("button", { name: "Knowledge", exact: true }),
      ).toBeVisible();
      await expect(page.getByTestId("dismiss-warning-bar")).toHaveCount(0);
      await expect(
        page.getByRole("button", { name: /^Update all$/i }),
      ).toHaveCount(0);
    } finally {
      expect(
        (await page.request.delete(`/api/v1/flows/${id}`, { headers })).ok(),
      ).toBeTruthy();
    }
  },
);
