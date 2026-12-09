import { getCanvasSelection } from "../get-canvas-selection";

describe("getCanvasSelection", () => {
  it("leaves an editable canvas as it was", () => {
    expect(
      getCanvasSelection({
        isPreviewActive: false,
        effectiveLocked: false,
        isBeingChanged: false,
      }),
    ).toEqual({
      elementsSelectable: true,
      inspectOnly: false,
      selectionKeyCode: undefined,
      defaultEdgeOptions: undefined,
    });
  });

  it("lets a locked or read-only canvas select components for inspection only", () => {
    expect(
      getCanvasSelection({
        isPreviewActive: false,
        effectiveLocked: true,
        isBeingChanged: false,
      }),
    ).toEqual({
      elementsSelectable: true,
      inspectOnly: true,
      selectionKeyCode: null,
      defaultEdgeOptions: { selectable: false },
    });
  });

  it("turns selection off while the flow is being changed or a version is shown", () => {
    for (const input of [
      { isPreviewActive: false, effectiveLocked: true, isBeingChanged: true },
      { isPreviewActive: true, effectiveLocked: false, isBeingChanged: false },
      { isPreviewActive: true, effectiveLocked: true, isBeingChanged: false },
    ]) {
      expect(getCanvasSelection(input)).toEqual({
        elementsSelectable: false,
        inspectOnly: false,
        selectionKeyCode: undefined,
        defaultEdgeOptions: undefined,
      });
    }
  });
});
