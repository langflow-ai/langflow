import type { Page } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { openStarterProject } from "../../utils/flow/open-starter-project";
import { mockAssistant } from "../../utils/mock-assistant";

const API_KEY_PROPOSAL = {
  event: "action_proposal",
  id: "proposal-key",
  kind: "create_api_key",
  payload: { name: "mcp-agent: scripts (2026-12-14)", expires_in_days: 7 },
};

const NEW_FLOW_PROPOSAL = {
  event: "action_proposal",
  id: "proposal-flow",
  kind: "create_flow",
  payload: {
    name: "Echo copy",
    description: "Chat Input to Chat Output",
    data: { nodes: [], edges: [] },
    node_types: ["ChatInput", "ChatOutput"],
    node_count: 2,
    edge_count: 1,
  },
};

function scheduleProposal(flowId: string) {
  return {
    event: "action_proposal",
    id: "proposal-schedule",
    kind: "schedule_flow",
    payload: {
      flow_id: flowId,
      flow_name: "Basic Prompting",
      cron: "",
      interval_minutes: 60,
      timezone: "UTC",
    },
  };
}

function openFlowId(page: Page): string {
  return new URL(page.url()).pathname.match(/\/flow\/([^/]+)/)?.[1] ?? "";
}

function sse(...events: object[]): string {
  return events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join("");
}

async function askAssistant(
  page: Page,
  proposals: object[] | (() => object[]),
) {
  await mockAssistant(page);
  await page.route("**/api/v1/agentic/assist/stream", async (route) => {
    await route.fulfill({
      body: sse(
        { event: "token", chunk: "Here is what I propose." },
        ...(typeof proposals === "function" ? proposals() : proposals),
        {
          event: "complete",
          data: {
            duration_seconds: 0.01,
            result: "Here is what I propose.",
            usage: { input_tokens: 5, output_tokens: 5, total_tokens: 10 },
            validated: false,
          },
        },
      ),
      contentType: "text/event-stream",
      status: 200,
    });
  });
  await openStarterProject(page, "Basic Prompting");
  await page.getByTestId("assistant-button").click();
  const textarea = page.getByTestId("assistant-input-textarea");
  await textarea.fill("set up what I need");
  await page.keyboard.press("Enter");
}

test.describe("Assistant action cards", { tag: ["@release"] }, () => {
  test("should create an API key only on click and show it once", async ({
    page,
  }) => {
    const keyRequests: Record<string, unknown>[] = [];
    await page.route("**/api/v1/api_key/", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      keyRequests.push(route.request().postDataJSON());
      await route.fulfill({
        body: JSON.stringify({
          id: "k1",
          api_key: "sk-e2e-created-key",
          name: "mcp-agent: scripts (2026-12-14)",
        }),
        contentType: "application/json",
        status: 200,
      });
    });

    await askAssistant(page, [API_KEY_PROPOSAL]);
    const card = page.getByTestId("assistant-action-create_api_key");
    await expect(card).toBeVisible();
    expect(keyRequests).toHaveLength(0);

    await card.getByRole("button", { name: /^create key$/i }).click();

    await expect(
      page.getByTestId("assistant-action-api-key-value"),
    ).toHaveValue("sk-e2e-created-key");
    expect(keyRequests).toHaveLength(1);
    expect(keyRequests[0].name).toBe("mcp-agent: scripts (2026-12-14)");
    expect(typeof keyRequests[0].expires_at).toBe("string");
    await expect(
      card.getByRole("button", { name: /^create key$/i }),
    ).toHaveCount(0);
  });

  test("should create a new flow and offer to open it, leaving the canvas as is", async ({
    page,
  }) => {
    await askAssistant(page, [NEW_FLOW_PROPOSAL]);
    // Registered after the starter project opened: that also POSTs /flows/.
    const flowRequests: Record<string, unknown>[] = [];
    await page.route("**/api/v1/flows/", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      flowRequests.push(route.request().postDataJSON());
      await route.fulfill({
        body: JSON.stringify({
          id: "e2e-new-flow",
          name: "Echo copy",
          data: { nodes: [], edges: [] },
        }),
        contentType: "application/json",
        status: 201,
      });
    });

    const card = page.getByTestId("assistant-action-create_flow");
    await expect(card).toContainText("Echo copy");
    const nodesBefore = await page.locator(".react-flow__node").count();

    await card.getByRole("button", { name: /^create flow$/i }).click();

    await expect(
      card.getByRole("button", { name: /^open flow$/i }),
    ).toBeVisible();
    expect(flowRequests).toHaveLength(1);
    expect(flowRequests[0].name).toBe("Echo copy");
    expect(await page.locator(".react-flow__node").count()).toBe(nodesBefore);
  });

  test("should schedule the open flow only on click and show the new component", async ({
    page,
  }) => {
    const scheduleRequests: Record<string, unknown>[] = [];
    page.on("request", (request) => {
      if (request.url().includes("/api/v1/agentic/actions/schedule")) {
        scheduleRequests.push(request.postDataJSON());
      }
    });

    await askAssistant(page, () => [scheduleProposal(openFlowId(page))]);
    const card = page.getByTestId("assistant-action-schedule_flow");
    await expect(card).toContainText("Runs every 60 minutes");
    expect(scheduleRequests).toHaveLength(0);
    const nodesBefore = await page.locator(".react-flow__node").count();

    await card.getByRole("button", { name: /^schedule$/i }).click();

    // Reloading the canvas closes the panel, as a restore does, to show the new component.
    await expect(page.locator(".react-flow__node")).toHaveCount(
      nodesBefore + 1,
    );
    expect(scheduleRequests).toEqual([
      {
        flow_id: openFlowId(page),
        cron: "",
        interval_minutes: 60,
        timezone: "UTC",
      },
    ]);
    const triggers = await page.request.get(
      `/api/v1/triggers?flow_id=${openFlowId(page)}`,
    );
    expect(
      (await triggers.json()).map((t: { state: string }) => t.state),
    ).toEqual(["active"]);
    // The person clicked it in the Assistant, so the canvas must not show an outside agent at work.
    const events = await page.request.get(
      `/api/v1/flows/${openFlowId(page)}/events?since=0`,
    );
    expect((await events.json()).events).toEqual([]);
    await page.getByTestId("assistant-button").click();
    await expect(card).toContainText("Done");
    await expect(card.getByRole("button", { name: /^schedule$/i })).toHaveCount(
      0,
    );
  });

  test("should dismiss a proposal without calling the API", async ({
    page,
  }) => {
    const keyRequests: string[] = [];
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        request.url().includes("/api/v1/api_key/")
      ) {
        keyRequests.push(request.url());
      }
    });

    await askAssistant(page, [API_KEY_PROPOSAL]);
    const card = page.getByTestId("assistant-action-create_api_key");
    await card.getByRole("button", { name: /^dismiss$/i }).click();

    await expect(card).toContainText("Dismissed");
    expect(keyRequests).toHaveLength(0);
  });

  test("should pass the live accessibility scan with action cards shown", async ({
    page,
  }) => {
    await askAssistant(page, () => [
      API_KEY_PROPOSAL,
      NEW_FLOW_PROPOSAL,
      scheduleProposal(openFlowId(page)),
    ]);
    await expect(
      page.getByTestId("assistant-action-schedule_flow"),
    ).toBeVisible();

    await page.runA11yScan("assistant-action-cards");
  });
});
