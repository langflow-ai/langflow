import { api } from "@/controllers/API/api";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { AllNodeType, FlowType } from "@/types/flow";
import {
  checkFlowVersion,
  settleNewerVersion,
} from "../use-check-flow-version";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn() },
}));

const prompt = (text: string) =>
  ({
    id: "Prompt-1",
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id: "Prompt-1",
      type: "Prompt",
      node: {
        display_name: "Prompt",
        template: { text: { type: "str", show: true, value: text } },
      },
    },
  }) as unknown as AllNodeType;

const flowAt = (text: string, version_token: string) =>
  ({
    id: "flow-1",
    name: "Flow",
    version_token,
    data: {
      nodes: [prompt(text)],
      edges: [],
      viewport: { x: 0, y: 0, zoom: 1 },
    },
  }) as unknown as FlowType;

const colleague = {
  last_modified_by: "user-2",
  last_modified_by_username: "carlos",
  updated_at: "2026-12-10T00:00:01+00:00",
};

describe("settling a newer version of a flow the person edited", () => {
  beforeEach(() => {
    localStorage.clear();
    useFlowConflictStore.setState({ conflict: null });
    useFlowsManagerStore.getState().setCurrentFlow(flowAt("base", "token-1"));
    useFlowStore.setState({
      nodes: [prompt("mine")],
      userEditedSinceLoad: true,
    });
    // The server has moved past the version the caller settles, so keeping mine must build on the
    // token it is given, not the one it reads.
    jest
      .mocked(api.get)
      .mockResolvedValue({ data: flowAt("theirs and the setting", "token-4") });
  });

  it("raises a conflict that names the author it is given and keeps mine on the token it is given", async () => {
    const check = await settleNewerVersion(
      "flow-1",
      flowAt("base", "token-1"),
      colleague,
      "token-3",
      "user-1",
    );

    expect(check).toEqual({ outcome: "conflict" });
    expect(useFlowConflictStore.getState().conflict).toMatchObject({
      author: { id: "user-2", username: "carlos" },
      isSelf: false,
      modifiedAt: colleague.updated_at,
      expectedToken: "token-1",
      currentToken: "token-3",
    });
  });
});

it("settles nothing on a flow the person left while it fetched the newer version", async () => {
  useFlowsManagerStore.getState().setCurrentFlow(flowAt("base", "token-1"));
  const other = { ...flowAt("other", "other-1"), id: "flow-2" };
  jest.mocked(api.get).mockImplementation(async () => {
    // The person opens another flow while the request is out.
    useFlowsManagerStore.getState().setCurrentFlow(other);
    return { data: flowAt("theirs", "token-3") };
  });

  const check = await settleNewerVersion(
    "flow-1",
    flowAt("base", "token-1"),
    colleague,
    "token-3",
    "user-1",
  );

  expect(check).toEqual({ outcome: "current" });
  expect(useFlowsManagerStore.getState().currentFlow).toBe(other);
  expect(useFlowStore.getState().nodes).toEqual(other.data?.nodes);
});

describe("a version check whose fetch the publish switch's reply overtakes", () => {
  // A colleague saved. The switch's reply carries their version into the saved copy and the canvas's
  // copy, but not into the live nodes, while the check fetches it.
  const checkOvertakenBySwitch = () => {
    const theirs = flowAt("theirs", "token-2");
    jest.mocked(api.get).mockImplementation(async (url: string) => {
      if (url.endsWith("/version-state"))
        return { data: { ...colleague, version_token: "token-2" } };
      useFlowsManagerStore.getState().setFlows([theirs]);
      useFlowStore.getState().setCurrentFlow(theirs);
      return { data: theirs };
    });
    return checkFlowVersion("flow-1", "user-1");
  };

  beforeEach(() => {
    localStorage.clear();
    useFlowConflictStore.setState({ conflict: null });
    useFlowsManagerStore.getState().setCurrentFlow(flowAt("base", "token-1"));
  });

  it("takes the colleague's version when the person made no edit", async () => {
    const check = await checkOvertakenBySwitch();

    expect(check).toEqual({ outcome: "adopted", author: "carlos" });
    expect(
      useFlowStore.getState().nodes[0].data.node?.template.text.value,
    ).toBe("theirs");
  });

  it("raises a conflict that names the colleague when the person edited", async () => {
    useFlowStore.setState({
      nodes: [prompt("mine")],
      userEditedSinceLoad: true,
    });

    const check = await checkOvertakenBySwitch();

    expect(check).toEqual({ outcome: "conflict" });
    // Built on the version the canvas holds, so a draft kept for a reload still finds the conflict.
    expect(useFlowConflictStore.getState().conflict).toMatchObject({
      author: { username: "carlos" },
      isSelf: false,
      expectedToken: "token-1",
      currentToken: "token-2",
    });
  });
});
