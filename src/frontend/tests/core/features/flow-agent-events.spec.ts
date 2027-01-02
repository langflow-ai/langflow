import type { Page } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";

// Opens a new flow and waits until its page is idle: an edit saved while the
// editor loads would arrive with the load itself, so after the idle poll only
// an agent's event can bring one in.
async function openBlankFlow(page: Page): Promise<string> {
  let eventPolls = 0;
  page.on("response", (response) => {
    if (
      response.request().method() === "GET" &&
      /\/flows\/[^/]+\/events/.test(response.url())
    ) {
      eventPolls += 1;
    }
  });

  await awaitBootstrapTest(page);

  await page.getByTestId("blank-flow").click();
  await page.waitForSelector('[data-testid="sidebar-search-input"]', {
    timeout: 30000,
  });

  const flowIdMatch = page.url().match(/flow\/([a-f0-9-]+)/);
  expect(flowIdMatch).not.toBeNull();

  await expect
    .poll(() => eventPolls, { timeout: 15000 })
    .toBeGreaterThanOrEqual(2);
  return flowIdMatch![1];
}

// Saves a component into the flow the way an outside agent does, then posts
// the event it sends after each edit.
async function saveComponentAsAgent(
  page: Page,
  flowId: string,
  type: string,
  position = { x: 200, y: 200 },
): Promise<void> {
  const saved = await page.evaluate(
    async ({ fid, kind, at }) => {
      const catalog = await (
        await fetch("/api/v1/all", { headers: {} })
      ).json();
      const template = Object.values(
        catalog as Record<string, Record<string, unknown>>,
      )
        .map((category) => category[kind])
        .find(Boolean);
      const flow = await (
        await fetch(`/api/v1/flows/${fid}`, { headers: {} })
      ).json();
      const node = {
        id: `${kind}-agent1`,
        type: "genericNode",
        position: at,
        data: { id: `${kind}-agent1`, type: kind, node: template },
      };
      const patch = await fetch(`/api/v1/flows/${fid}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          data: {
            ...flow.data,
            nodes: [...(flow.data?.nodes ?? []), node],
          },
        }),
      });
      const event = await fetch(`/api/v1/flows/${fid}/events`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          type: "component_added",
          summary: `Added ${kind}`,
        }),
      });
      return [patch.status, event.status];
    },
    { fid: flowId, kind: type, at: position },
  );
  expect(saved).toEqual([200, 201]);
}

async function addComponentAsAgent(page: Page): Promise<void> {
  const flowId = await openBlankFlow(page);
  await saveComponentAsAgent(page, flowId, "ChatOutput");
}

// A component already measured on the canvas, then one the agent places far
// away: the shape where a fit used to frame only the first one.
async function addFarComponentAsAgent(page: Page): Promise<string> {
  const flowId = await openBlankFlow(page);
  await saveComponentAsAgent(page, flowId, "ChatOutput");
  await expect(page.getByTestId("title-Chat Output")).toBeVisible({
    timeout: 8000,
  });
  await saveComponentAsAgent(page, flowId, "ChatInput", { x: 2400, y: 1600 });
  return flowId;
}

// axe skips contrast over a gradient, so read the badge's text color and each
// gradient stop and work out the WCAG ratio here.
async function lowestTextContrast(
  page: Page,
  testId = "agent-touched-badge",
): Promise<number> {
  return page.getByTestId(testId).evaluate((el) => {
    const style = getComputedStyle(el);
    const channels = (color: string): number[] => {
      const srgb = color.match(/color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)/);
      if (srgb) return srgb.slice(1, 4).map(Number);
      return (color.match(/[\d.]+/g) ?? [])
        .slice(0, 3)
        .map((v) => Number(v) / 255);
    };
    const luminance = ([r, g, b]: number[]) => {
      const lin = (c: number) =>
        c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
    };
    const text = luminance(channels(style.color));
    const stops =
      style.backgroundImage.match(/color\(srgb[^)]*\)|rgba?\([^)]*\)/g) ?? [];
    return Math.min(
      ...stops.map((stop) => {
        const [hi, lo] = [luminance(channels(stop)), text].sort(
          (a, b) => b - a,
        );
        return (hi + 0.05) / (lo + 0.05);
      }),
    );
  });
}

test.describe("Flow Agent Events", () => {
  test(
    "should announce agent work to screen readers and clear it on settle",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
      await awaitBootstrapTest(page);

      // Create a blank flow
      await page.getByTestId("blank-flow").click();

      // Wait for the flow editor to load
      await page.waitForSelector('[data-testid="sidebar-search-input"]', {
        timeout: 30000,
      });

      // Get the flow ID from the URL
      const url = page.url();
      const flowIdMatch = url.match(/flow\/([a-f0-9-]+)/);
      expect(flowIdMatch).not.toBeNull();
      const flowId = flowIdMatch![1];

      // Post an event via the page's fetch (uses the page's auth cookies/headers)
      await page.evaluate(async (fid: string) => {
        await fetch(`/api/v1/flows/${fid}/events`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            type: "component_added",
            summary: "Added OpenAI Model",
          }),
        });
      }, flowId);

      // The canvas marks the components the agent changes; the status region
      // carries the latest event summary for screen readers.
      const agentStatus = page
        .getByRole("status")
        .filter({ hasText: "Agent: Added OpenAI Model" });
      await expect(agentStatus).toHaveCount(1, { timeout: 15000 });

      // Post a flow_settled event
      await page.evaluate(async (fid: string) => {
        await fetch(`/api/v1/flows/${fid}/events`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            type: "flow_settled",
            summary: "Done building",
          }),
        });
      }, flowId);

      await expect(agentStatus).toHaveCount(0, { timeout: 15000 });
    },
  );

  test(
    "should zoom to fit once the agent stops adding components",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
      const flowId = await addFarComponentAsAgent(page);

      // The next change after the additions, as when the agent starts
      // connecting what it placed.
      const status = await page.evaluate(async (fid: string) => {
        const response = await fetch(`/api/v1/flows/${fid}/events`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            type: "component_configured",
            summary: "Configured ChatInput",
          }),
        });
        return response.status;
      }, flowId);
      expect(status).toBe(201);

      await expect(page.getByTestId("title-Chat Input")).toBeInViewport({
        timeout: 8000,
      });
      await expect(page.getByTestId("title-Chat Output")).toBeInViewport();
    },
  );

  test(
    "should zoom to fit when the agent's work ends on an added component",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
      await addFarComponentAsAgent(page);

      // Nothing follows the addition, so the reload when the work settles
      // (10 s without events) frames it.
      await expect(page.getByTestId("title-Chat Input")).toBeInViewport({
        timeout: 25000,
      });
      await expect(page.getByTestId("title-Chat Output")).toBeInViewport();
    },
  );

  test(
    "should show each agent edit on the canvas while the agent is still working",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
      await addComponentAsAgent(page);

      // The server calls the work done only after 10 s without events, so a
      // component that shows up sooner was painted while the agent worked.
      await expect(page.getByTestId("title-Chat Output")).toBeVisible({
        timeout: 8000,
      });
      const marked = page
        .locator("[data-agent-touched]")
        .filter({ has: page.getByTestId("title-Chat Output") });
      await expect(marked).toHaveCount(1);
      await expect(marked.getByTestId("agent-touched-badge")).toHaveText(
        "Agent",
      );
      expect(await lowestTextContrast(page)).toBeGreaterThanOrEqual(4.5);
      await page.runA11yScan("flow-agent-live-edit");
    },
  );

  test(
    "should say why the canvas is locked until the agent finishes",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
      const flowId = await openBlankFlow(page);
      await saveComponentAsAgent(page, flowId, "ChatOutput");

      const pill = page.getByTestId("agent-working-pill");
      await expect(pill).toContainText("The agent is editing this flow", {
        timeout: 8000,
      });
      await expect(pill).toContainText("Added ChatOutput");
      expect(
        await lowestTextContrast(page, "agent-working-pill"),
      ).toBeGreaterThanOrEqual(4.5);

      // A long change summary is truncated, and the pill stays clear of the flow toolbar.
      const posted = await page.evaluate(async (fid) => {
        const response = await fetch(`/api/v1/flows/${fid}/events`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            type: "connection_added",
            summary: `Connected ext:google:GmailSendComponent@official-${"x".repeat(80)} to Agent`,
          }),
        });
        return response.status;
      }, flowId);
      expect(posted).toBe(201);
      await expect(pill).toContainText("Connected ext:google", {
        timeout: 8000,
      });
      const pillBox = await pill.boundingBox();
      const toolbarBox = await page
        .getByRole("button", { name: "Playground", exact: true })
        .boundingBox();
      expect(pillBox && toolbarBox).toBeTruthy();
      expect(pillBox!.width).toBeLessThanOrEqual(36 * 16);
      expect(pillBox!.y).toBeGreaterThanOrEqual(
        toolbarBox!.y + toolbarBox!.height,
      );

      const settled = await page.evaluate(async (fid) => {
        const response = await fetch(`/api/v1/flows/${fid}/events`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ type: "flow_settled", summary: "Done" }),
        });
        return response.status;
      }, flowId);
      expect(settled).toBe(201);
      await expect(pill).toBeHidden({ timeout: 8000 });
    },
  );

  test(
    "should tell the person the agent finished, on any page",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
      let finishedPolls = 0;
      page.on("response", (response) => {
        if (/\/flows\/events\/finished/.test(response.url())) {
          finishedPolls += 1;
        }
      });

      await awaitBootstrapTest(page, { skipModal: true });

      // The first answer only sets where the next one starts.
      await expect
        .poll(() => finishedPolls, { timeout: 15000 })
        .toBeGreaterThanOrEqual(1);

      const flowName = `Agent Made ${Date.now()}`;
      const saved = await page.evaluate(async (name: string) => {
        const created = await fetch("/api/v1/flows/", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name, data: { nodes: [], edges: [] } }),
        });
        const { id } = await created.json();
        const event = await fetch(`/api/v1/flows/${id}/events`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ type: "flow_settled", summary: "" }),
        });
        return [created.status, event.status];
      }, flowName);
      expect(saved).toEqual([201, 201]);

      await expect(
        page.getByText(`The agent finished its work on "${flowName}"`),
      ).toBeVisible({ timeout: 15000 });
      await expect(page.getByText(flowName, { exact: true })).toBeVisible();
    },
  );
  test(
    "should tell an agent which flow is open on screen",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
      await awaitBootstrapTest(page);
      await page.getByTestId("blank-flow").click();
      await page.waitForSelector('[data-testid="sidebar-search-input"]', {
        timeout: 30000,
      });
      const flowId = page.url().match(/flow\/([a-f0-9-]+)/)![1];

      // The flow page's own poll is what marks the flow as open.
      await expect
        .poll(
          async () =>
            page.evaluate(async () => {
              const response = await fetch("/api/v1/flows/events/open", {
                headers: {},
              });
              const { flows } = await response.json();
              return flows[0] ? [flows[0].id, flows[0].on_screen] : [];
            }),
          { timeout: 15000 },
        )
        .toEqual([flowId, true]);
    },
  );
  test(
    "should show the owner's API run of the open flow on the canvas",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
      // Record when the canvas's run-event stream is live, so the run cannot
      // start before the server knows the canvas is listening.
      await page.addInitScript(() => {
        const Native = window.EventSource;
        window.EventSource = class extends Native {
          constructor(url: string | URL, init?: EventSourceInit) {
            super(url, init);
            this.addEventListener("connected", () => {
              (
                window as unknown as { canvasListening: boolean }
              ).canvasListening = true;
            });
          }
        };
      });
      await awaitBootstrapTest(page, { skipModal: true });

      // Chat Input to Chat Output from today's catalog, so the run never
      // depends on component code frozen in an old flow file.
      const created = await page.evaluate(async () => {
        const catalog = await (
          await fetch("/api/v1/all", { headers: {} })
        ).json();
        type CatalogEntry = {
          outputs: { name: string; types: string[] }[];
          template: { input_value: { input_types: string[]; type: string } };
        };
        const find = (type: string) =>
          Object.values(catalog as Record<string, Record<string, CatalogEntry>>)
            .map((category) => category[type])
            .find(Boolean) as CatalogEntry;
        const chatInput = find("ChatInput");
        const chatOutput = find("ChatOutput");
        const source = {
          dataType: "ChatInput",
          id: "ChatInput-agentrun",
          name: chatInput.outputs[0].name,
          output_types: chatInput.outputs[0].types,
        };
        const target = {
          fieldName: "input_value",
          id: "ChatOutput-agentrun",
          inputTypes: chatOutput.template.input_value.input_types,
          type: chatOutput.template.input_value.type,
        };
        const handle = (value: object) =>
          JSON.stringify(value).replace(/"/g, "œ");
        const data = {
          nodes: [
            {
              id: source.id,
              type: "genericNode",
              position: { x: 0, y: 0 },
              data: { id: source.id, type: "ChatInput", node: chatInput },
            },
            {
              id: target.id,
              type: "genericNode",
              position: { x: 500, y: 0 },
              data: { id: target.id, type: "ChatOutput", node: chatOutput },
            },
          ],
          edges: [
            {
              id: `reactflow__edge-${source.id}${handle(source)}-${target.id}${handle(target)}`,
              source: source.id,
              target: target.id,
              sourceHandle: handle(source),
              targetHandle: handle(target),
              data: { sourceHandle: source, targetHandle: target },
            },
          ],
        };
        const response = await fetch("/api/v1/flows/", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: `Agent Run ${Date.now()}`, data }),
        });
        const key = await fetch("/api/v1/api_key/", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: "agent-run-e2e" }),
        });
        return {
          id: (await response.json()).id as string,
          apiKey: (await key.json()).api_key as string,
        };
      });

      await page.goto(`/flow/${created.id}`);
      await expect
        .poll(
          () =>
            page.evaluate(
              () =>
                (window as unknown as { canvasListening?: boolean })
                  .canvasListening === true,
            ),
          { timeout: 15000 },
        )
        .toBe(true);

      // The run goes through the API with the owner's key, as an agent's run_flow does.
      const status = await page.evaluate(
        async ({ id, apiKey }: { id: string; apiKey: string }) =>
          (
            await fetch(`/api/v1/run/${id}?stream=true`, {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "x-api-key": apiKey,
              },
              body: JSON.stringify({ input_value: "hi from an agent" }),
            })
          ).status,
        created,
      );
      expect(status).toBe(200);

      await expect(page.getByTestId("node_duration_chat output")).toBeVisible({
        timeout: 15000,
      });
    },
  );

  test.describe("in the dark theme", () => {
    test.use({ colorScheme: "dark" });

    test(
      "should keep the agent tab readable",
      { tag: ["@release", "@api"] },
      async ({ page }) => {
        await addComponentAsAgent(page);

        await expect(page.locator("#body")).toHaveClass(/dark/);
        await expect(page.getByTestId("agent-touched-badge")).toHaveText(
          "Agent",
          { timeout: 8000 },
        );
        expect(await lowestTextContrast(page)).toBeGreaterThanOrEqual(4.5);
        expect(
          await lowestTextContrast(page, "agent-working-pill"),
        ).toBeGreaterThanOrEqual(4.5);
        await page.runA11yScan("flow-agent-live-edit-dark");
      },
    );
  });
});
