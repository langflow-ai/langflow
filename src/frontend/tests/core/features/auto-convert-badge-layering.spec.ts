import type { Page } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";
import { TIMEOUTS } from "../../utils/constants/timeouts";

type Template = {
  template: Record<string, { type?: string; input_types?: string[] }>;
};
type Position = { x: number; y: number };

const PARSER = "ParserComponent-p";

const encodeHandle = (handle: Record<string, unknown>) =>
  JSON.stringify(
    Object.fromEntries(
      Object.entries(handle).sort(([a], [b]) => a.localeCompare(b)),
    ),
  ).replace(/"/g, "œ");

/** Chat Input -> Parser, converting Message to JSON. Parser sits at the origin. */
async function openFlow(page: Page, chatInputPosition: Position) {
  const all = (await (await page.request.get("/api/v1/all")).json()) as Record<
    string,
    Record<string, Template>
  >;
  const find = (name: string) =>
    Object.values(all).find((category) => name in category)![name];
  const parser = find("ParserComponent");
  const node = (id: string, type: string, position: Position) => ({
    id,
    type: "genericNode",
    position,
    data: { id, type, node: find(type), showNode: true },
  });
  const sourceHandle = {
    dataType: "ChatInput",
    id: "ChatInput-c",
    name: "message",
    output_types: ["Message"],
  };
  const targetHandle = {
    fieldName: "input_data",
    id: PARSER,
    inputTypes: parser.template.input_data.input_types,
    type: parser.template.input_data.type,
  };

  const created = await page.request.post("/api/v1/flows/", {
    data: {
      name: `auto-convert-layering-${Date.now()}`,
      data: {
        nodes: [
          node("ChatInput-c", "ChatInput", chatInputPosition),
          node(PARSER, "ParserComponent", { x: 0, y: 0 }),
        ],
        edges: [
          {
            id: "converting-edge",
            source: "ChatInput-c",
            target: PARSER,
            sourceHandle: encodeHandle(sourceHandle),
            targetHandle: encodeHandle(targetHandle),
            data: {
              sourceHandle,
              targetHandle,
              autoConvert: { version: 1, to: "JSON" },
            },
          },
        ],
        viewport: { x: 0, y: 0, zoom: 1 },
      },
    },
  });
  expect(created.status()).toBe(201);
  await page.goto(`/flow/${(await created.json()).id}`);
  await expect(page.getByTestId("auto-convert-badge")).toBeVisible({
    timeout: TIMEOUTS.standard,
  });
}

/**
 * Whether the badge shows on screen, found by comparing pixels with and without it.
 * Hit testing can't tell: an open menu makes everything outside it inert.
 */
async function isBadgePainted(page: Page): Promise<boolean> {
  const badge = page.getByTestId("auto-convert-badge");
  const clip = (await badge.boundingBox())!;
  const capture = () => page.screenshot({ clip, animations: "disabled" });
  const shown = await capture();
  await badge.evaluate((element) => {
    element.style.visibility = "hidden";
  });
  const hidden = await capture();
  await badge.evaluate((element) => {
    element.style.visibility = "";
  });
  return !shown.equals(hidden);
}

const selectParser = (page: Page) =>
  page
    .locator(`.react-flow__node[data-id="${PARSER}"]`)
    .getByTestId("title-Parser")
    .click();

test(
  "the conversion badge paints above a component but below its open menu",
  { tag: ["@release", "@components"] },
  async ({ page }) => {
    await awaitBootstrapTest(page, { skipModal: true });
    await openFlow(page, { x: 300, y: -244 });
    expect(await isBadgePainted(page)).toBe(true);

    await selectParser(page);
    await expect(page.getByTestId("more-options-modal")).toBeVisible();
    expect(await isBadgePainted(page)).toBe(true);

    await page.getByTestId("more-options-modal").click();
    await expect(page.getByRole("listbox")).toBeVisible();
    await expect.poll(() => isBadgePainted(page)).toBe(false);

    await page.keyboard.press("Escape");
    await expect.poll(() => isBadgePainted(page)).toBe(true);
  },
);

test(
  "the conversion badge paints below the toolbar of a selected component",
  { tag: ["@release", "@components"] },
  async ({ page }) => {
    await awaitBootstrapTest(page, { skipModal: true });
    await openFlow(page, { x: 0, y: -420 });
    expect(await isBadgePainted(page)).toBe(true);

    await selectParser(page);
    await expect(page.getByTestId("more-options-modal")).toBeVisible();
    await expect.poll(() => isBadgePainted(page)).toBe(false);
  },
);
