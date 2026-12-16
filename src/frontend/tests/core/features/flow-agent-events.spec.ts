import { expect, test } from "../../fixtures";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";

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
    "should show each agent edit on the canvas while the agent is still working",
    { tag: ["@release", "@api"] },
    async ({ page }) => {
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
      const flowId = flowIdMatch![1];

      // An edit saved while the editor loads would arrive with the load itself;
      // after the idle poll, only the agent's event can bring it in.
      await expect
        .poll(() => eventPolls, { timeout: 15000 })
        .toBeGreaterThanOrEqual(2);

      // Save a component into the flow the way an outside agent does, then
      // post the event it sends after each edit.
      const saved = await page.evaluate(async (fid: string) => {
        const catalog = await (
          await fetch("/api/v1/all", { headers: {} })
        ).json();
        const template = Object.values(
          catalog as Record<string, Record<string, unknown>>,
        )
          .map((category) => category.ChatOutput)
          .find(Boolean);
        const flow = await (
          await fetch(`/api/v1/flows/${fid}`, { headers: {} })
        ).json();
        const node = {
          id: "ChatOutput-agent1",
          type: "genericNode",
          position: { x: 200, y: 200 },
          data: { id: "ChatOutput-agent1", type: "ChatOutput", node: template },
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
            summary: "Added ChatOutput",
          }),
        });
        return [patch.status, event.status];
      }, flowId);
      expect(saved).toEqual([200, 201]);

      // The server calls the work done only after 10 s without events, so a
      // component that shows up sooner was painted while the agent worked.
      await expect(page.getByTestId("title-Chat Output")).toBeVisible({
        timeout: 8000,
      });
      await expect(
        page
          .locator("[data-agent-touched]")
          .filter({ has: page.getByTestId("title-Chat Output") }),
      ).toHaveCount(1);
      await page.runA11yScan("flow-agent-live-edit");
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
});
