import { readFile } from "node:fs/promises";
import type { Page } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { adjustScreenView } from "../../utils/adjust-screen-view";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";
import { TIMEOUTS } from "../../utils/constants/timeouts";

// A trigger's event reaches one field of a downstream component through an
// edge that names the field to read. These specs cover the round trip a flow
// owner takes: map in the picker, save, reopen, export and import, and run.

type TemplateField = {
  value?: unknown;
  input_types?: string[];
  type?: string;
};
type ComponentTemplate = {
  display_name: string;
  template: Record<string, TemplateField>;
};

const TRIGGER_ID = "InboundWebhookTrigger-fmsrc";
const TEXT_OUTPUT_ID = "TextOutput-fmdst";
const NOTIFY_ID = "Notify-fmdst";

const EVENT = {
  kind: "inbound_webhook",
  event_id: "evt-1",
  payload: { customer: { name: "Ada", id: "cus_42" } },
};

/** Handle ids keep their keys sorted, with `"` written as `œ`. */
const encodeHandle = (handle: Record<string, unknown>) =>
  JSON.stringify(
    Object.fromEntries(
      Object.entries(handle).sort(([a], [b]) => a.localeCompare(b)),
    ),
    (_key, value) => (value === undefined ? null : value),
  ).replace(/"/g, "œ");

async function componentTemplates(page: Page) {
  const all = (await (await page.request.get("/api/v1/all")).json()) as Record<
    string,
    Record<string, ComponentTemplate>
  >;
  return (name: string): ComponentTemplate =>
    structuredClone(
      Object.values(all).find((category) => name in category)![name],
    );
}

const node = (
  id: string,
  type: string,
  template: ComponentTemplate,
  x: number,
) => ({
  id,
  type: "genericNode",
  position: { x, y: 0 },
  data: { id, type, node: template },
});

/** The trigger's Event output, mapped into Text Output's Inputs field. */
function mappedTriggerEdge(textOutput: ComponentTemplate, path: string[]) {
  const sourceHandle = {
    dataType: "InboundWebhookTrigger",
    id: TRIGGER_ID,
    name: "trigger_event",
    output_types: ["JSON"],
  };
  const targetHandle = {
    fieldName: "input_value",
    id: TEXT_OUTPUT_ID,
    inputTypes: textOutput.template.input_value.input_types,
    type: textOutput.template.input_value.type,
  };
  return {
    id: `fm-${TRIGGER_ID}-${TEXT_OUTPUT_ID}`,
    source: TRIGGER_ID,
    target: TEXT_OUTPUT_ID,
    sourceHandle: encodeHandle(sourceHandle),
    targetHandle: encodeHandle(targetHandle),
    data: {
      sourceHandle,
      targetHandle,
      fieldMapping: { version: 1, path, onMissing: "error" },
    },
  };
}

async function createFlow(
  page: Page,
  name: string,
  { target, mapped }: { target: "TextOutput" | "Notify"; mapped?: string[] },
): Promise<string> {
  const find = await componentTemplates(page);
  const trigger = find("InboundWebhookTrigger");
  const targetTemplate = find(target);
  const targetId = target === "TextOutput" ? TEXT_OUTPUT_ID : NOTIFY_ID;

  const created = await page.request.post("/api/v1/flows/", {
    data: {
      name: `${name}-${Date.now()}`,
      data: {
        nodes: [
          node(TRIGGER_ID, "InboundWebhookTrigger", trigger, 0),
          node(targetId, target, targetTemplate, 500),
        ],
        edges: mapped ? [mappedTriggerEdge(targetTemplate, mapped)] : [],
        viewport: { x: 0, y: 0, zoom: 1 },
      },
    },
  });
  expect(created.status()).toBe(201);
  return (await created.json()).id;
}

/**
 * Resolves once the flow is saved and the flow list that the save refreshes
 * has loaded again. Reloading before then cancels the list request, and the
 * page fixture reports a canceled request as one that never settled.
 */
function waitForSaveAndListRefresh(page: Page) {
  let saved = false;
  return page.waitForResponse(
    (response) => {
      const url = new URL(response.url());
      const method = response.request().method();
      if (
        method === "PATCH" &&
        url.pathname.startsWith("/api/v1/flows/") &&
        response.ok()
      ) {
        saved = true;
        return false;
      }
      // The list loads flows, then saved components.
      return (
        saved &&
        method === "GET" &&
        url.pathname === "/api/v1/flows/" &&
        url.searchParams.get("components_only") === "true"
      );
    },
    { timeout: TIMEOUTS.long },
  );
}

async function openFlow(page: Page, flowId: string) {
  await page.goto(`/flow/${flowId}`);
  await adjustScreenView(page);
}

async function savedEdges(page: Page, flowId: string) {
  const flow = await (await page.request.get(`/api/v1/flows/${flowId}`)).json();
  return flow.data.edges as {
    targetHandle: string;
    data: { fieldMapping?: unknown };
  }[];
}

test.beforeEach(async ({ page }) => {
  // The delayed assistant onboarding popover would take focus from the picker.
  await page.addInitScript(() => {
    localStorage.setItem("langflow-assistant-discovered", "true");
  });
  await awaitBootstrapTest(page, { skipModal: true });
});

test(
  "maps a trigger field through the picker and keeps it after reload, export, and import",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    const flowId = await createFlow(page, "field-mapping-picker", {
      target: "TextOutput",
    });
    await openFlow(page, flowId);

    // A JSON output dropped on a text input opens the picker instead of
    // connecting the whole output.
    await page
      .getByRole("button", {
        name: "Output handle for Event on node Inbound Webhook",
      })
      .dragTo(
        page.getByRole("button", {
          name: "Input handle for Inputs on node Text Output",
        }),
      );
    const dialog = page.getByTestId("field-mapping-dialog");
    await expect(dialog).toBeVisible({ timeout: TIMEOUTS.standard });
    await expect(dialog.getByTestId("field-mapping-no-sample")).toBeVisible();

    await dialog
      .getByTestId("field-mapping-path-input")
      .fill("payload.customer.name");
    const saved = waitForSaveAndListRefresh(page);
    await dialog.getByTestId("field-mapping-save").click();
    await expect(dialog).toBeHidden();

    const chip = page.getByTestId("field-mapping-chip-input_value");
    const label = page.getByTestId("edge-field-mapping-label");
    await expect(chip).toContainText("payload.customer.name");
    await expect(label).toContainText("payload.customer.name");
    await saved;

    expect(
      (await savedEdges(page, flowId)).map(({ data }) => data.fieldMapping),
    ).toEqual([
      {
        version: 1,
        path: ["payload", "customer", "name"],
        onMissing: "error",
      },
    ]);

    await page.reload();
    await expect(chip).toContainText("payload.customer.name", {
      timeout: TIMEOUTS.standard,
    });
    await expect(label).toContainText("payload.customer.name");

    // Export the flow as a user would, then import that file.
    await page.getByTestId("publish-button").click();
    await page.getByRole("menuitem", { name: "Export" }).click();
    const download = page.waitForEvent("download");
    await page.getByTestId("modal-export-button").click();
    const exported = await readFile((await (await download).path())!, "utf8");
    expect(JSON.parse(exported).data.edges[0].data.fieldMapping).toEqual({
      version: 1,
      path: ["payload", "customer", "name"],
      onMissing: "error",
    });

    const upload = await page.request.post("/api/v1/flows/upload/", {
      multipart: {
        file: {
          name: "field-mapping.json",
          mimeType: "application/json",
          buffer: Buffer.from(exported),
        },
      },
    });
    expect(upload.status()).toBe(201);
    const [imported] = (await upload.json()) as { id: string }[];

    await openFlow(page, imported.id);
    await expect(chip).toContainText("payload.customer.name", {
      timeout: TIMEOUTS.standard,
    });
    await expect(label).toContainText("payload.customer.name");
  },
);

test(
  "maps a trigger field into a text field that has no handle",
  { tag: ["@release", "@workspace"] },
  async ({ page }) => {
    const flowId = await createFlow(page, "field-mapping-no-handle", {
      target: "Notify",
    });
    await openFlow(page, flowId);

    const handleName = "Input handle for Context Key on node Notify";
    await expect(page.getByRole("button", { name: handleName })).toHaveCount(0);

    await page.getByTestId("field-mapping-map-context_key").click();
    const dialog = page.getByTestId("field-mapping-dialog");
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole("radio", { name: "Inbound Webhook · Event" }),
    ).toBeChecked();

    await dialog
      .getByTestId("field-mapping-path-input")
      .fill("payload.customer.id");
    const saved = waitForSaveAndListRefresh(page);
    await dialog.getByTestId("field-mapping-save").click();
    await expect(dialog).toBeHidden();

    // While mapped, the field shows a handle for the edge and the path chip.
    await expect(page.getByRole("button", { name: handleName })).toBeVisible();
    const chip = page.getByTestId("field-mapping-chip-context_key");
    await expect(chip).toContainText("payload.customer.id");
    await expect(page.getByTestId("edge-field-mapping-label")).toContainText(
      "payload.customer.id",
    );
    await expect(page.getByTestId("field-mapping-map-context_key")).toHaveCount(
      0,
    );
    await saved;

    const [edge] = await savedEdges(page, flowId);
    expect(edge.targetHandle).toContain("œfieldNameœ:œcontext_keyœ");
    expect(edge.data.fieldMapping).toEqual({
      version: 1,
      path: ["payload", "customer", "id"],
      onMissing: "error",
    });

    // The edge survives loading the flow again.
    await page.reload();
    await expect(chip).toContainText("payload.customer.id", {
      timeout: TIMEOUTS.standard,
    });
    await expect(page.getByRole("button", { name: handleName })).toBeVisible();
    expect(await savedEdges(page, flowId)).toHaveLength(1);
  },
);

test(
  "a run started with a trigger event passes the mapped field",
  { tag: ["@release", "@api"] },
  async ({ page }) => {
    const flowId = await createFlow(page, "field-mapping-run", {
      target: "TextOutput",
      mapped: ["payload", "customer", "name"],
    });
    const apiKey = (
      await (
        await page.request.post("/api/v1/api_key/", {
          data: { name: "field-mapping-e2e" },
        })
      ).json()
    ).api_key as string;

    const run = await page.request.post(`/api/v1/run/${flowId}?stream=false`, {
      headers: { "x-api-key": apiKey },
      data: {
        input_value: "",
        output_type: "any",
        tweaks: { [TRIGGER_ID]: { event_payload: JSON.stringify(EVENT) } },
      },
    });

    expect(run.ok()).toBe(true);
    const outputs = (await run.json()).outputs as {
      outputs: {
        component_id: string;
        results: { text?: { text?: string } };
      }[];
    }[];
    const textOutput = outputs
      .flatMap((entry) => entry.outputs)
      .find((output) => output.component_id === TEXT_OUTPUT_ID);
    expect(textOutput?.results.text?.text).toBe("Ada");
  },
);

test(
  "a canvas run without a trigger event says why the field is empty",
  { tag: ["@release", "@components"] },
  async ({ page }) => {
    const flowId = await createFlow(page, "field-mapping-no-event", {
      target: "TextOutput",
      mapped: ["payload", "customer", "name"],
    });
    await openFlow(page, flowId);

    const textOutput = page.locator(`[data-id="${TEXT_OUTPUT_ID}"]`);
    await textOutput.hover();
    await textOutput.getByTestId("button_run_text output").click();

    const failed = textOutput.getByTestId("node_status_icon_text output_error");
    await expect(failed).toBeVisible({ timeout: TIMEOUTS.long });
    await failed.hover();
    await expect(page.getByRole("tooltip")).toContainText(
      "Inbound Webhook has no trigger event, because the run was not started by the trigger.",
    );
  },
);
