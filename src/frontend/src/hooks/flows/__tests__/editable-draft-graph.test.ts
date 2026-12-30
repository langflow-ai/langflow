import { cloneDeep, set } from "lodash";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowType } from "@/types/flow";
import { hasUnsavedDraft } from "../editable-draft-graph";

const agent = {
  display_name: "Agent",
  outputs: [{ name: "response" }],
  template: { system_prompt: { value: "today" } },
};
const flow = {
  id: "flow",
  data: {
    nodes: [{ id: "Agent-1", position: { x: 0, y: 0 }, data: { node: agent } }],
    edges: [{ id: "edge", source: "Agent-1", target: "Output-1" }],
  },
} as unknown as FlowType;

const isUnsaved = (
  path: string,
  value: unknown,
  userEditedSinceLoad = true,
) => {
  const { data } = set(cloneDeep(flow), `data.${path}`, value);
  useFlowsManagerStore.setState({ currentFlow: flow });
  useFlowStore.setState({
    currentFlow: { ...flow, data },
    userEditedSinceLoad,
  });
  useVersionPreviewStore.setState({ draft: data });
  return hasUnsavedDraft();
};

it("ignores a component name translated while loading the flow", () => {
  expect(isUnsaved("nodes[0].data.node.display_name", "Agente", false)).toBe(
    false,
  );
});

it.each([
  ["a prompt", "nodes[0].data.node.template.system_prompt.value", "tomorrow"],
  ["a name", "nodes[0].data.node.display_name", "Greeter"],
  ["a move", "nodes[0].position.x", 5],
  ["a connection", "edges[0].target", "Output-2"],
])("counts %s as unsaved work", (_, path, value) => {
  expect(isUnsaved(path, value)).toBe(true);
});

it.each([
  ["a selection", "nodes[0].selected", true],
  ["a size on the screen", "nodes[0].measured", { width: 320, height: 500 }],
  ["the version of Langflow", "nodes[0].data.node.lf_version", "1.14.2"],
  ["a key without a value", "nodes[0].data.node.outputs[0].hidden", undefined],
  ["a connection that lights up", "edges[0].animated", true],
])("doesn't count %s, which also changes without an edit", (_, path, value) => {
  expect(isUnsaved(path, value)).toBe(false);
});
