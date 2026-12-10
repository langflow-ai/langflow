import {
  changesOnlyPinnedRun,
  flowRunPath,
  searchWithPinnedRun,
} from "../run-link";

const RUN_A = "11111111-1111-4111-8111-111111111111";
const RUN_B = "22222222-2222-4222-8222-222222222222";

const at = (pathname: string, search = "", hash = "") => ({
  pathname,
  search,
  hash,
});

describe("flowRunPath", () => {
  it("links to the flow page with the run pinned", () => {
    expect(flowRunPath("flow-1", RUN_A)).toBe(`/flow/flow-1?run=${RUN_A}`);
  });

  it("encodes the flow ID as one path segment", () => {
    expect(flowRunPath("a/b c", RUN_A)).toBe(`/flow/a%2Fb%20c?run=${RUN_A}`);
  });
});

describe("searchWithPinnedRun", () => {
  it("adds the run to an empty query", () => {
    expect(searchWithPinnedRun("", RUN_A)).toBe(`?run=${RUN_A}`);
  });

  it("replaces a pinned run and keeps every other parameter", () => {
    expect(searchWithPinnedRun(`?tab=x&run=${RUN_B}&y=2`, RUN_A)).toBe(
      `?tab=x&run=${RUN_A}&y=2`,
    );
  });
});

describe("changesOnlyPinnedRun", () => {
  it.each([
    ["pins a run", at("/flow/f"), at("/flow/f", `?run=${RUN_A}`)],
    [
      "moves to another run",
      at("/flow/f", `?run=${RUN_A}`),
      at("/flow/f", `?run=${RUN_B}`),
    ],
    ["clears the pin", at("/flow/f", `?run=${RUN_A}`), at("/flow/f")],
    [
      "keeps other parameters in another order",
      at("/flow/f", "?a=1&b=2"),
      at("/flow/f", `?b=2&run=${RUN_A}&a=1`),
    ],
  ])("is true when the navigation %s", (_name, current, next) => {
    expect(changesOnlyPinnedRun(current, next)).toBe(true);
  });

  it.each([
    ["goes to another flow", at("/flow/f"), at("/flow/g", `?run=${RUN_A}`)],
    [
      "leaves the folder route",
      at("/flow/f/folder/p"),
      at("/flow/f", `?run=${RUN_A}`),
    ],
    [
      "also changes another parameter",
      at("/flow/f", "?version=v1"),
      at("/flow/f", `?run=${RUN_A}`),
    ],
    ["changes the hash", at("/flow/f"), at("/flow/f", `?run=${RUN_A}`, "#x")],
    [
      "changes nothing",
      at("/flow/f", `?run=${RUN_A}`),
      at("/flow/f", `?run=${RUN_A}`),
    ],
  ])("is false when the navigation %s", (_name, current, next) => {
    expect(changesOnlyPinnedRun(current, next)).toBe(false);
  });
});
