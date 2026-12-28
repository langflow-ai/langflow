import type { AllNodeType } from "@/types/flow";
import { nodesCanSuspend, templateRequestsApproval } from "../tool-approval";

const catalog = (value: unknown) => ({ tool_catalog: { value } });
const catalogAction = (approval_actions: unknown, status = true) => ({
  name: "fetch_content",
  tags: ["fetch_content"],
  status,
  approval_actions,
});

describe("templateRequestsApproval", () => {
  it("should_request_approval_when_a_tool_mode_row_needs_it", () => {
    expect(
      templateRequestsApproval({
        tools_metadata: {
          value: [{ approval_actions: [] }, { approval_actions: ["approve"] }],
        },
      }),
    ).toBe(true);
  });

  it("should_request_approval_when_a_catalog_action_needs_it", () => {
    expect(
      templateRequestsApproval(
        catalog([
          { id: "r1", actions: [catalogAction([])] },
          { id: "r2", actions: [catalogAction(["approve", "reject"])] },
        ]),
      ),
    ).toBe(true);
  });

  it("should_fail_closed_when_the_row_or_action_is_switched_off", () => {
    expect(
      templateRequestsApproval(
        catalog([
          {
            id: "r1",
            status: false,
            actions: [catalogAction(["approve"], false)],
          },
        ]),
      ),
    ).toBe(true);
  });

  it("should_not_request_approval_when_no_action_needs_it", () => {
    expect(
      templateRequestsApproval({
        tools_metadata: { value: [{ approval_actions: [] }, {}] },
        ...catalog([{ id: "r1", actions: [catalogAction([]), {}] }]),
      }),
    ).toBe(false);
  });

  it.each([
    ["no template", undefined],
    ["a null template", null],
    ["a string template", "template"],
    ["an empty template", {}],
    ["a catalog that is not a list", catalog({ id: "r1" })],
    ["a catalog of non-objects", catalog([null, 3, "row", []])],
    ["rows whose actions are not a list", catalog([{ actions: "approve" }])],
    ["actions that are null", catalog([{ actions: [null, 7] }])],
    ["a catalog field with no value", { tool_catalog: null }],
  ])("should_not_throw_or_pause_for_%s", (_, template) => {
    expect(templateRequestsApproval(template)).toBe(false);
  });
});

describe("templateRequestsApproval — approval_actions truthiness", () => {
  const toolModeRow = (approval_actions: unknown) => ({
    tools_metadata: { value: [{ approval_actions }] },
  });

  it.each([
    ["an object with a key", { approve: true }],
    ["a string", "approve"],
    ["a non-zero number", 1],
    ["true", true],
  ])("should_request_approval_when_approval_actions_is_%s", (_, value) => {
    expect(templateRequestsApproval(toolModeRow(value))).toBe(true);
    expect(
      templateRequestsApproval(catalog([{ actions: [catalogAction(value)] }])),
    ).toBe(true);
  });

  it.each([
    ["an empty object", {}],
    ["an empty list", []],
    ["an empty string", ""],
    ["zero", 0],
    ["null", null],
    ["false", false],
    ["undefined", undefined],
  ])("should_not_request_approval_when_approval_actions_is_%s", (_, value) => {
    expect(templateRequestsApproval(toolModeRow(value))).toBe(false);
    expect(
      templateRequestsApproval(catalog([{ actions: [catalogAction(value)] }])),
    ).toBe(false);
  });
});

describe("nodesCanSuspend", () => {
  const node = (id: string, type: string, template: object = {}) => ({
    id,
    type: "genericNode",
    data: { id, type, node: { template } },
  });
  const group = (
    id: string,
    nodes: unknown,
    template: Record<string, unknown> = {},
  ) => ({
    id,
    type: "genericNode",
    data: {
      id,
      type: "GroupNode",
      node: { template, flow: { data: { nodes, edges: [] } } },
    },
  });
  const proxied = (childId: string, field: string, value: unknown) => ({
    value,
    proxy: { id: childId, field },
  });
  const catalogRows = (approval_actions: unknown) => [
    { id: "r1", actions: [catalogAction(approval_actions)] },
  ];
  const agent = (approval_actions: unknown) =>
    node("Agent-X", "Agent", catalog(catalogRows(approval_actions)));
  const suspends = (nodes: unknown) => nodesCanSuspend(nodes as AllNodeType[]);
  const toolModeApproval = node("URL-1", "URLComponent", {
    tools_metadata: { value: [{ approval_actions: ["approve"] }] },
  });

  it("should_suspend_when_a_top_level_node_is_human_input", () => {
    expect(
      suspends([node("C-1", "ChatInput"), node("H-1", "HumanInput")]),
    ).toBe(true);
  });

  it("should_suspend_when_a_catalog_approval_is_inside_a_group", () => {
    expect(
      suspends([node("C-1", "ChatInput"), group("G-1", [agent(["approve"])])]),
    ).toBe(true);
  });

  it("should_suspend_when_a_tool_mode_approval_is_two_groups_deep", () => {
    expect(
      suspends([
        group("G-2", [
          node("O-1", "ChatOutput"),
          group("G-1", [toolModeApproval]),
        ]),
      ]),
    ).toBe(true);
  });

  it("should_suspend_when_human_input_is_inside_a_group", () => {
    expect(suspends([group("G-1", [node("H-1", "HumanInput")])])).toBe(true);
  });

  it("should_not_suspend_when_a_group_has_no_approval", () => {
    expect(
      suspends([node("C-1", "ChatInput"), group("G-1", [agent([])])]),
    ).toBe(false);
  });

  // QA repro: approval turned on from the Group node after grouping.
  it("should_suspend_when_approval_is_only_on_the_group_field", () => {
    const flow = [
      node("C-1", "ChatInput"),
      group("G-1", [agent([])], {
        "tool_catalog_Agent-X": proxied(
          "Agent-X",
          "tool_catalog",
          catalogRows(["approve", "reject"]),
        ),
      }),
    ];
    expect(suspends(flow)).toBe(true);
  });

  it("should_not_suspend_when_the_group_field_switched_off_a_stale_child_approval", () => {
    const flow = [
      group("G-1", [agent(["approve"])], {
        "tool_catalog_Agent-X": proxied(
          "Agent-X",
          "tool_catalog",
          catalogRows([]),
        ),
      }),
    ];
    expect(suspends(flow)).toBe(false);
  });

  it("should_use_the_outer_group_value_when_groups_are_nested", () => {
    const nested = (inner: unknown, outer: unknown) => [
      group(
        "G-2",
        [
          group("G-1", [agent([])], {
            "tool_catalog_Agent-X": proxied(
              "Agent-X",
              "tool_catalog",
              catalogRows(inner),
            ),
          }),
        ],
        {
          "tool_catalog_Agent-X_G-1": proxied(
            "G-1",
            "tool_catalog_Agent-X",
            catalogRows(outer),
          ),
        },
      ),
    ];
    expect(suspends(nested([], ["approve"]))).toBe(true);
    expect(suspends(nested(["approve"], []))).toBe(false);
  });

  it.each([
    ["no nodes", []],
    ["nodes that are not a list", { id: "n1" }],
    ["null nodes", null],
    ["a group with no flow", [{ type: "genericNode", data: { node: {} } }]],
    [
      "a group whose nodes are not a list",
      [group("G-1", { n1: toolModeApproval })],
    ],
    ["a group whose nodes are a string", [group("G-1", "HumanInput")]],
  ])("should_not_throw_or_suspend_for_%s", (_, nodes) => {
    expect(suspends(nodes)).toBe(false);
  });
});
