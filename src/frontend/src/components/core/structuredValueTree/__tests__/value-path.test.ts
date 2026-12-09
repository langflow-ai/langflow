import {
  formatValuePath,
  isSameValuePath,
  isValuePathAncestor,
  valuePathKey,
} from "../value-path";

describe("formatValuePath", () => {
  it.each([
    [[], ""],
    [["data"], "data"],
    [["data", "items", 0, "id"], "data.items[0].id"],
    [[0, "id"], "[0].id"],
    [["matrix", 1, 2], "matrix[1][2]"],
    [["_private", "$ref"], "_private.$ref"],
    [["__proto__"], "__proto__"],
  ])("formats %j as %s", (path, expected) => {
    expect(formatValuePath(path)).toBe(expected);
  });

  it.each([
    [["headers", "x-request-id"], 'headers["x-request-id"]'],
    [["a.b"], '["a.b"]'],
    [["first name"], '["first name"]'],
    [[""], '[""]'],
    [["1st"], '["1st"]'],
    [['say "hi"'], '["say \\"hi\\""]'],
    [["data", "0"], 'data["0"]'],
  ])("quotes the key that is not an identifier in %j", (path, expected) => {
    expect(formatValuePath(path)).toBe(expected);
  });

  it("keeps an object key named 0 apart from the first array item", () => {
    expect(formatValuePath(["0"])).not.toBe(formatValuePath([0]));
    expect(valuePathKey(["0"])).not.toBe(valuePathKey([0]));
  });
});

describe("path comparison", () => {
  it("matches equal paths segment by segment and type by type", () => {
    expect(isSameValuePath(["a", 0], ["a", 0])).toBe(true);
    expect(isSameValuePath([], [])).toBe(true);
    expect(isSameValuePath(["a", 0], ["a", "0"])).toBe(false);
    expect(isSameValuePath(["a"], ["a", 0])).toBe(false);
    expect(isSameValuePath(["a"], null)).toBe(false);
    expect(isSameValuePath(undefined, [])).toBe(false);
  });

  it("finds strict ancestors only", () => {
    expect(isValuePathAncestor([], ["a"])).toBe(true);
    expect(isValuePathAncestor(["a"], ["a", 0, "b"])).toBe(true);
    expect(isValuePathAncestor(["a"], ["a"])).toBe(false);
    expect(isValuePathAncestor(["a", 0], ["a", "0", "b"])).toBe(false);
    expect(isValuePathAncestor(["b"], ["a", "b"])).toBe(false);
    expect(isValuePathAncestor([], null)).toBe(false);
  });
});
