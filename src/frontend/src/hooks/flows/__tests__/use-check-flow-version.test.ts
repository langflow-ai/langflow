import { api } from "@/controllers/API/api";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType, GenericNodeType } from "@/types/flow";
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
  }) as unknown as GenericNodeType;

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
    jest
      .mocked(api.get)
      .mockResolvedValue({ data: flowAt("theirs and the setting", "token-4") });
  });

  it("names the author and uses the token of the graph the dialog displays", async () => {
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
      currentToken: "token-4",
      theirFlow: flowAt("theirs and the setting", "token-4"),
    });
    expect(api.get).toHaveBeenCalledTimes(1);
  });
});

it("settles nothing on a flow the person left while it fetched the newer version", async () => {
  useFlowsManagerStore.getState().setCurrentFlow(flowAt("base", "token-1"));
  const other = { ...flowAt("other", "other-1"), id: "flow-2" };
  jest.mocked(api.get).mockImplementation(async () => {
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
  const checkOvertakenBySwitch = (
    theirs = flowAt("theirs", "token-2"),
    author = colleague,
  ) => {
    jest.mocked(api.get).mockImplementation(async (url: string) => {
      if (url.endsWith("/version-state"))
        return { data: { ...author, version_token: "token-2" } };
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

  it.each([
    colleague,
    {
      ...colleague,
      last_modified_by: "user-1",
      last_modified_by_username: "me",
    },
  ])(
    "adopts a rename by $last_modified_by_username even when no input changed",
    async (author) => {
      const theirs = flowAt("base", "token-2");
      const node = theirs.data!.nodes[0].data.node!;
      node.display_name = "Renamed prompt";
      node.template.text.advanced = true;
      const check = await checkOvertakenBySwitch(theirs, author);

      expect(useFlowStore.getState().nodes[0].data.node).toMatchObject({
        display_name: "Renamed prompt",
        template: { text: { advanced: true } },
      });
      expect(check).toEqual({
        outcome: "adopted",
        author: author.last_modified_by_username,
      });
    },
  );

  it("raises a conflict that names the colleague when the person edited", async () => {
    useFlowStore.setState({
      nodes: [prompt("mine")],
      userEditedSinceLoad: true,
    });

    const check = await checkOvertakenBySwitch();

    expect(check).toEqual({ outcome: "conflict" });
    expect(useFlowConflictStore.getState().conflict).toMatchObject({
      author: { username: "carlos" },
      isSelf: false,
      expectedToken: "token-1",
      currentToken: "token-2",
    });
  });

  it.each(["advanced setting", "display name"])(
    "takes a colleague's %s without interrupting Run after the local edit saved",
    async (change) => {
      useFlowStore.setState({ userEditedSinceLoad: true });
      const theirs = flowAt("base", "token-2");
      const node = theirs.data!.nodes[0].data.node!;
      if (change === "display name") node.display_name = "Renamed";
      else node.template.text.advanced = true;

      expect(await checkOvertakenBySwitch(theirs)).toEqual({
        outcome: "current",
      });
      expect(useFlowConflictStore.getState().conflict).toBeNull();
      expect(useFlowStore.getState().nodes[0].data.node).toMatchObject(node);
      expect(useFlowsManagerStore.getState().currentFlow?.version_token).toBe(
        "token-2",
      );
    },
  );

  it.each([undefined, "1.13.0"])(
    "takes a colleague's rename after Run updated lf_version from %s",
    async (savedVersion) => {
      const saved = flowAt("base", "token-1");
      const savedNode = saved.data!.nodes[0];
      if (savedVersion && savedNode.type === "genericNode") {
        savedNode.data.node.lf_version = savedVersion;
      }
      useFlowsManagerStore.getState().setCurrentFlow(saved);
      const built = prompt("base");
      built.data.node.lf_version = "1.14.0";
      useFlowStore.setState({ nodes: [built], userEditedSinceLoad: true });
      const theirs = flowAt("base", "token-2");
      theirs.data!.nodes[0].data.node!.display_name = "Renamed";

      expect(await checkOvertakenBySwitch(theirs)).toEqual({
        outcome: "current",
      });
      expect(useFlowConflictStore.getState().conflict).toBeNull();
      expect(useFlowStore.getState().nodes[0].data.node?.display_name).toBe(
        "Renamed",
      );
    },
  );

  it("does not discard a local advanced setting when the colleague renamed a component", async () => {
    const mine = prompt("base");
    mine.data.node.lf_version = "1.14.0";
    mine.data.node.template.text.advanced = true;
    useFlowStore.setState({ nodes: [mine], userEditedSinceLoad: true });
    const theirs = flowAt("base", "token-2");
    theirs.data!.nodes[0].data.node!.display_name = "Renamed";

    expect(await checkOvertakenBySwitch(theirs)).toEqual({
      outcome: "conflict",
    });
    expect(
      useFlowStore.getState().nodes[0].data.node?.template.text.advanced,
    ).toBe(true);
  });
});
