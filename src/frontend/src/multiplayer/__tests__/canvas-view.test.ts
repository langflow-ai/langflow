import { mergeShown, withNodeViewState } from "../canvas-view";
import { loadEngine } from "../engine";

type JsonObject = Record<string, unknown>;

beforeAll(() => loadEngine());

const node = (
  id: string,
  value: string,
  extra: JsonObject = {},
  field: JsonObject = {},
): JsonObject => ({
  id,
  position: { x: 0, y: 0 },
  data: {
    node: { template: { model: { value, ...field } } },
  },
  ...extra,
});

// The merge function is the canvas view's own; the view state it keeps comes
// from the engine's node schema.
const withNodeState = (next: JsonObject, shown: JsonObject) => {
  const merged = mergeShown([next], [shown], (a, b) => {
    for (const key of ["selected", "measured"]) {
      if (key in b) a[key] = b[key];
    }
    return a;
  });
  return merged[0];
};

describe("mergeShown", () => {
  it("keeps the object of a node that did not change", () => {
    const shown = [node("a", "gpt", { selected: true })];
    const next = [node("a", "gpt")];
    const merged = mergeShown(next, shown, (a, b) => {
      a.selected = b.selected;
      return a;
    });
    expect(merged[0]).toBe(shown[0]);
  });

  it("takes the new value and keeps the view state of the canvas", () => {
    const shown = node("a", "gpt", { selected: true, measured: { width: 1 } });
    const merged = withNodeState(node("a", "claude"), shown);
    expect(merged).not.toBe(shown);
    expect((merged.data as JsonObject).node).toEqual({
      template: { model: { value: "claude" } },
    });
    expect(merged.selected).toBe(true);
    expect(merged.measured).toEqual({ width: 1 });
  });

  it("shows a node new to the canvas unselected", () => {
    const merged = mergeShown(
      [node("b", "x", { selected: true })],
      [],
      (a) => a,
    );
    expect(merged[0].selected).toBe(false);
  });

  it("keeps the canvas's view state keys from the engine's schema", () => {
    const shown = node(
      "a",
      "gpt",
      { selected: true, width: 300 },
      { options: ["gpt", "claude"], display_name: "Model" },
    );
    const next = node("a", "claude", { selected: false }, { options: ["gpt"] });
    const merged = withNodeViewState(next, shown) as JsonObject;
    const model = ((merged.data as JsonObject).node as JsonObject)
      .template as JsonObject;
    expect(model.model).toEqual({
      value: "claude",
      options: ["gpt", "claude"],
      display_name: "Model",
    });
    expect(merged.selected).toBe(true);
    expect(merged.width).toBe(300);
  });
});
