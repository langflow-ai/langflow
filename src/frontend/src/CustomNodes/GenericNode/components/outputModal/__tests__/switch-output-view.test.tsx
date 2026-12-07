import { render, screen } from "@testing-library/react";
import SwitchOutputView from "../components/switchOutputView";

let mockRows: unknown[] = [
  { type: "invoice", data: { total: 3, currency: "EUR" } },
];
let mockOutputTypes = ["Table"];

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({
      nodes: [
        {
          id: "context",
          data: {
            node: { outputs: [{ name: "messages", types: mockOutputTypes }] },
          },
        },
      ],
      flowPool: {
        context: [
          {
            data: {
              outputs: {
                messages: { type: "array", message: { raw: mockRows } },
              },
            },
          },
        ],
      },
    }),
}));

jest.mock("@/components/core/dataOutputComponent", () => ({
  __esModule: true,
  default: ({ rows }: { rows: unknown[] }) => (
    <pre data-testid="table-rows">{JSON.stringify(rows)}</pre>
  ),
}));

jest.mock("@/components/core/jsonOutputComponent/json-output-view", () => ({
  __esModule: true,
  default: () => null,
}));

it.each(["Table", "DataFrame"])(
  "preserves the data column and sibling columns of %s output",
  (outputType) => {
    mockOutputTypes = [outputType];
    render(
      <SwitchOutputView
        nodeId="context"
        outputName="messages"
        type="outputs"
      />,
    );
    expect(JSON.parse(screen.getByTestId("table-rows").textContent!)).toEqual(
      mockRows,
    );
  },
);

it("still unwraps legacy Data envelopes for non-table output", () => {
  mockOutputTypes = ["Data"];
  render(
    <SwitchOutputView nodeId="context" outputName="messages" type="outputs" />,
  );
  expect(JSON.parse(screen.getByTestId("table-rows").textContent!)).toEqual([
    { total: 3, currency: "EUR" },
  ]);
});

it("reads a table of message records as a conversation", () => {
  mockOutputTypes = ["DataFrame"];
  mockRows = [
    { type: "system", data: { content: "Cite primary sources." } },
    { type: "human", data: { content: "What changed?" } },
    {
      type: "ai",
      data: {
        content: "",
        tool_calls: [{ name: "search", args: { query: "notes" }, id: "1" }],
      },
    },
    { type: "tool", data: { content: "Faster startup.", tool_call_id: "1" } },
  ];
  render(
    <SwitchOutputView nodeId="context" outputName="messages" type="outputs" />,
  );
  expect(screen.queryByTestId("table-rows")).not.toBeInTheDocument();
  expect(
    screen.getAllByRole("listitem").map((item) => item.textContent),
  ).toEqual([
    "SystemCite primary sources.",
    "UserWhat changed?",
    'AIsearch({"query":"notes"})',
    "Tool resultFaster startup.",
  ]);
});

it.each([
  [
    "tool calls that are not a list",
    { content: "", tool_calls: { name: "x" } },
  ],
  ["a tool call with no name", { content: "", tool_calls: [null] }],
  ["a role that is not text", { content: "x", role: { a: 1 } }],
])("shows a message table with %s as a plain table", (_case, data) => {
  mockOutputTypes = ["DataFrame"];
  mockRows = [{ type: "chat", data }];
  render(
    <SwitchOutputView nodeId="context" outputName="messages" type="outputs" />,
  );
  expect(JSON.parse(screen.getByTestId("table-rows").textContent!)).toEqual(
    mockRows,
  );
});
