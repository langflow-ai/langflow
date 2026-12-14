import { randomUUID } from "node:crypto";
import type { Page } from "@playwright/test";
import type { APIClassType, APIObjectType } from "../../../src/types/api";
import type {
  EdgeType,
  FlowType,
  GenericNodeType,
} from "../../../src/types/flow";
import type { FlowVersionEntry } from "../../../src/types/flow/version";
import { expect, test } from "../../fixtures";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";
import { mockAssistant } from "../../utils/mock-assistant";

test.beforeEach(async ({ page }) => {
  await awaitBootstrapTest(page, { skipModal: true, seedFlowIfEmpty: false });
});

async function holdReply(page: Page, url: string, method: "POST" | "PATCH") {
  let release = () => {};
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(url, async (route) => {
    if (route.request().method() !== method) return route.fallback();
    const response = await route.fetch();
    await hold;
    await route.fulfill({ response });
  });
  return release;
}

async function createHistory(
  page: Page,
  type: string,
  field: string,
  options: { selectedOutput?: string; projectId?: string } = {},
) {
  const response = await page.request.get("/api/v1/all");
  expect(response.ok()).toBeTruthy();
  const catalog = (await response.json()) as APIObjectType;
  const component = Object.values(catalog).find((bundle) => bundle[type])?.[
    type
  ];
  if (!component) throw new Error(`Missing ${type} component`);
  const id = `${type.split(" ")[0]}-${randomUUID()}`;
  const graph = (
    text: string | null,
    output?: string,
  ): {
    nodes: GenericNodeType[];
    edges: EdgeType[];
    viewport: { x: number; y: number; zoom: number };
  } => {
    const node: APIClassType = structuredClone(component);
    node.template[field].value = text;
    return {
      nodes:
        text === null
          ? []
          : [
              {
                id,
                type: "genericNode",
                position: { x: 0, y: 0 },
                data: { id, type, node, selected_output: output },
              },
            ],
      edges: [],
      viewport: { x: 0, y: 0, zoom: 1 },
    };
  };
  const draft = graph("Live draft", options.selectedOutput);
  if (type === "Agent") draft.nodes[0].data.node.template.n_messages.value = 20;
  const created = await page.request.post("/api/v1/flows/", {
    data: { name: id, folder_id: options.projectId, data: draft },
  });
  expect(created.ok()).toBeTruthy();
  const flow = (await created.json()) as FlowType;
  const url = `/api/v1/flows/${flow.id}`;
  async function snapshot(data: ReturnType<typeof graph>) {
    const response = await page.request.post(`${url}/versions/`, {
      data: { data },
    });
    expect(response.ok()).toBeTruthy();
    const version = (await response.json()) as FlowVersionEntry;
    return page.getByRole("button", { name: version.version_tag });
  }
  async function readDraft() {
    const saved = await page.request.get(url);
    expect(saved.ok()).toBeTruthy();
    const savedFlow = (await saved.json()) as FlowType;
    return savedFlow.data?.nodes[0];
  }
  async function leaveAndRead() {
    await page
      .getByTestId("app-header")
      .getByTestId("icon-ChevronLeft")
      .click();
    await expect(page.getByTestId("mainpage_title").first()).toBeVisible();
    return readDraft();
  }
  return {
    url,
    snapshot,
    graph,
    catalog,
    readDraft,
    leaveAndRead,
    open: () => page.goto(`/flow/${flow.id}`),
  };
}

test(
  "history shows an implicitly selected output and restores its connected input without reverting sibling fields",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    const history = await createHistory(
      page,
      "ConditionalRouter",
      "input_text",
    );
    try {
      const graph = history.graph("");
      const router = graph.nodes[0];
      router.data.node.template.match_text.value = "Restored match";
      const agent = Object.values(history.catalog).find(
        (bundle) => bundle.Agent,
      )?.Agent;
      const other = agent?.outputs?.find(
        (output) => output.name === "structured_response",
      );
      const response = agent?.outputs?.find(
        (output) => output.name === "response",
      );
      if (!agent || !other || !response)
        throw new Error("Missing Agent outputs");
      const source = `Agent-${randomUUID()}`;
      graph.nodes.push({
        id: source,
        type: "genericNode",
        position: { x: -490, y: 0 },
        data: {
          id: source,
          type: "Agent",
          node: {
            ...agent,
            outputs: [
              { ...other, selected: undefined },
              { ...response, selected: "Message" },
            ],
          },
        },
      });
      const sourceHandle = {
        dataType: "Agent",
        id: source,
        name: "response",
        output_types: ["Message"],
      };
      const input = router.data.node.template.input_text;
      const targetHandle = {
        fieldName: "input_text",
        id: router.id,
        inputTypes: input.input_types,
        type: input.type,
      };
      const handleId = (handle: object) =>
        JSON.stringify(handle).replaceAll('"', "œ");
      graph.edges.push({
        id: randomUUID(),
        source,
        target: router.id,
        sourceHandle: handleId(sourceHandle),
        targetHandle: handleId(targetHandle),
        data: { sourceHandle, targetHandle },
      });
      const version = await history.snapshot(graph);
      await history.open();
      const editor = page.locator(".react-flow:not(#version-preview)");
      const literal = editor.getByTestId("popover-anchor-input-input_text");
      await expect(literal).toHaveValue("Live draft", { timeout: 30000 });
      await page.getByTestId("sidebar-nav-versions").click();
      await version.click();
      await expect(
        page.locator("#version-preview .react-flow__edge-path"),
      ).toHaveCount(1);
      const edgeMenu = page.getByTestId("edge-context-menu-trigger");
      await expect(edgeMenu).toHaveCount(0);
      await expect(literal).toHaveValue("Live draft");
      const restore = page.getByRole("button", {
        name: "Restore",
        exact: true,
      });
      await restore.click();
      await restore.last().click();
      await expect(page.locator("#version-preview")).toHaveCount(0);
      await expect(literal).toBeDisabled();
      await expect(
        editor.getByTestId("popover-anchor-input-match_text"),
      ).toHaveValue("Restored match");
      await expect(edgeMenu).toHaveCount(1);
      await page.getByTestId("sidebar-nav-versions").click();
      await expect(edgeMenu).toHaveCount(0);
      await expect(editor.locator(".react-flow__edge-path")).toHaveCount(1);
      await page.getByTestId("sidebar-nav-components").click();
      await expect(edgeMenu).toHaveCount(1);
      expect((await history.leaveAndRead())?.data).toMatchObject({
        node: { template: { match_text: { value: "Restored match" } } },
      });
    } finally {
      await page.request.delete(history.url);
    }
  },
);

test(
  "leaving history without restoring keeps the saved draft and its selected output",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    const history = await createHistory(page, "Agent", "system_prompt", {
      selectedOutput: "structured_response",
    });
    try {
      const version = await history.snapshot(history.graph("Archived version"));
      await history.open();
      const prompt = page
        .locator(".react-flow:not([inert])")
        .getByTestId("textarea_str_system_prompt");
      await expect(prompt).toHaveValue("Live draft", { timeout: 30000 });
      await page
        .getByTestId("div-generic-node")
        .click({ position: { x: 25, y: 24 } });
      await expect(page.locator(".react-flow__node.selected")).toHaveCount(1);
      await page.getByTestId("sidebar-nav-versions").click();
      await expect(page.locator(".react-flow__node")).toHaveAttribute(
        "inert",
        "",
      );
      await version.click();
      await expect(prompt).toHaveValue("Archived version");
      await page
        .locator("#version-preview .react-flow__pane")
        .click({ position: { x: 60, y: 180 } });
      await page.keyboard.press("ControlOrMeta+Period");
      await page.getByTestId("sidebar-nav-components").click();
      await expect(
        prompt,
        "Preview shortcuts must not minimize the draft node",
      ).toBeVisible();
      await expect(prompt).toHaveValue("Live draft");
      expect((await history.leaveAndRead())?.data).toMatchObject({
        selected_output: "structured_response",
        node: { template: { system_prompt: { value: "Live draft" } } },
      });
    } finally {
      await page.request.delete(history.url);
    }
  },
);

test(
  "Assistant Apply preserves the draft when its reply arrives during version preview",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    await mockAssistant(page);
    const created = await page.request.post("/api/v1/projects/", {
      data: { name: randomUUID(), project_type: "agent-harness" },
    });
    expect(created.ok()).toBeTruthy();
    const project = (await created.json()) as { id: string; name: string };
    const projectUrl = `/api/v1/projects/${project.id}`;
    const release = await holdReply(page, projectUrl, "PATCH");
    try {
      const history = await createHistory(page, "Agent", "system_prompt", {
        selectedOutput: "response",
        projectId: project.id,
      });
      const archive = history.graph("Archived version");
      archive.nodes[0].data.node.template.n_messages.value = 3;
      const version = await history.snapshot(archive);
      const proposal = {
        event: "flow_update",
        action: "edit_project_config",
        id: randomUUID(),
        project_id: project.id,
        project_name: project.name,
        changes: [
          {
            key: "n_messages",
            label: "History messages",
            before: null,
            before_text: null,
            after: 7,
            after_text: "7",
            removed: false,
          },
        ],
      };
      await page.route("**/api/v1/agentic/assist/stream", (route) =>
        route.fulfill({
          contentType: "text/event-stream",
          body: [proposal, { event: "complete", data: { result: "Proposed" } }]
            .map((event) => `data: ${JSON.stringify(event)}\n\n`)
            .join(""),
        }),
      );
      await history.open();
      const prompt = page
        .locator(".react-flow:not([inert])")
        .getByTestId("textarea_str_system_prompt");
      await expect(prompt).toHaveValue("Live draft", { timeout: 30000 });
      await page.getByTestId("assistant-button").click();
      await page
        .getByTestId("assistant-input-textarea")
        .fill("Keep 7 history messages");
      await page.getByTestId("assistant-send-button").click();
      const panel = page.getByTestId("assistant-panel");
      const apply = panel.getByRole("button", { name: "Apply", exact: true });
      await apply.click();
      const savedDraft = {
        selected_output: "response",
        node: {
          template: {
            n_messages: { value: 7 },
            system_prompt: { value: "Live draft" },
          },
        },
      };
      await expect
        .poll(history.readDraft, { timeout: 15000 })
        .toMatchObject({ data: savedDraft });
      await expect(apply).toBeDisabled();
      await page.getByTestId("sidebar-nav-versions").click();
      await version.click();
      await expect(prompt).toHaveValue("Archived version");
      const delivered = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === projectUrl &&
          response.request().method() === "PATCH",
      );
      const checked = page.waitForResponse(`${history.url}/version-state`);
      release();
      const [patch, state] = await Promise.all([delivered, checked]);
      expect(patch.ok()).toBeTruthy();
      expect(state.ok()).toBeTruthy();
      await expect(prompt).toHaveValue("Archived version");
      await page.getByTestId("sidebar-nav-components").click();
      await page.getByTestId("assistant-button").click();
      await expect(panel.getByText("Applied", { exact: true })).toBeVisible();
      await expect(prompt).toHaveValue("Live draft");
      await page
        .getByTestId("div-generic-node")
        .click({ position: { x: 25, y: 24 } });
      await page.locator(".react-flow__node.selected").press("ArrowRight");
      await expect
        .poll(async () => (await history.readDraft())?.position.x, {
          timeout: 20000,
        })
        .toBeGreaterThan(0);
      const saved = await history.leaveAndRead();
      expect(saved?.position.x).toBeGreaterThan(0);
      expect(saved?.data).toMatchObject(savedDraft);
    } finally {
      release();
      await expect(await page.request.delete(projectUrl)).toBeOK();
    }
  },
);

test(
  "late prompt validation cannot replace a restored version of the same node",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    const history = await createHistory(page, "Prompt Template", "template");
    const validation = "**/validate/prompt*";
    const release = await holdReply(page, validation, "POST");
    try {
      const empty = await history.snapshot(history.graph(null));
      const version = await history.snapshot(history.graph("Restored text"));
      await history.open();
      const requested = page.waitForRequest(validation);
      await page.getByText("{+}", { exact: true }).click();
      await requested;
      await page.getByTestId("sidebar-nav-versions").click();
      await empty.click();
      const archive = page.locator("#version-preview");
      await expect(archive).toBeVisible();
      await expect(archive.locator(".react-flow__node")).toHaveCount(0);
      await version.click();
      await expect(archive.locator(".react-flow__node")).toHaveCount(1);
      const restore = page.getByRole("button", {
        name: "Restore",
        exact: true,
      });
      await restore.click();
      await restore.last().click();
      await expect(archive).toHaveCount(0);
      const validated = page.waitForResponse(validation);
      release();
      const response = await validated;
      expect(response.ok()).toBeTruthy();
      await response.finished();
      await expect(
        page.locator(".react-flow__node [contenteditable]"),
      ).toHaveText("Restored text");
      expect((await history.leaveAndRead())?.data).toMatchObject({
        node: { template: { template: { value: "Restored text" } } },
      });
    } finally {
      release();
      await page.request.delete(history.url);
    }
  },
);
