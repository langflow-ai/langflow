import { resolveArtifactFlow } from "../resolve-artifact-flow";

const flows = new Map([["flow-1", "Sales pipeline"]]);

describe("resolveArtifactFlow", () => {
  it("resolves a flow it can name", () => {
    expect(resolveArtifactFlow("flow-1", flows, false)).toEqual({
      state: "resolved",
      flowId: "flow-1",
      name: "Sales pipeline",
    });
  });

  it("reads a null flow_id as the deleted flow it is", () => {
    expect(resolveArtifactFlow(null, flows, false)).toEqual({
      state: "deleted",
    });
  });

  it("reads an undefined flow_id the same way", () => {
    expect(resolveArtifactFlow(undefined, flows, false)).toEqual({
      state: "deleted",
    });
  });

  it("keeps a dangling id unresolved instead of calling it deleted", () => {
    expect(resolveArtifactFlow("flow-404", flows, false)).toEqual({
      state: "unresolved",
      flowId: "flow-404",
    });
  });

  it("waits while the flow list is still loading", () => {
    expect(resolveArtifactFlow("flow-404", new Map(), true)).toEqual({
      state: "pending",
    });
  });

  it("does not wait for a flow_id that is already null", () => {
    expect(resolveArtifactFlow(null, new Map(), true)).toEqual({
      state: "deleted",
    });
  });

  it("treats a flow with an empty name as unresolved, not as a blank link", () => {
    expect(
      resolveArtifactFlow("flow-2", new Map([["flow-2", ""]]), false),
    ).toEqual({ state: "unresolved", flowId: "flow-2" });
  });
});
