import { renderHook } from "@testing-library/react";
import { useRenderedFences } from "../use-rendered-fences";

const message = "```mermaid\ngraph TD;A-->B\n```\n";

describe("useRenderedFences", () => {
  it("should answer for the fence on the line the parser reported", () => {
    const { result } = renderHook(() => useRenderedFences(message, true));

    expect(result.current("mermaid", 1)).toEqual({
      kind: "mermaid",
      defaultTab: "preview",
      isStreaming: false,
    });
  });

  it("should flag an open renderable fence as streaming, on the code tab", () => {
    const { result } = renderHook(() =>
      useRenderedFences("```mermaid\ngraph TD;A--", true),
    );

    expect(result.current("mermaid", 1)).toEqual({
      kind: "mermaid",
      defaultTab: "code",
      isStreaming: true,
    });
  });

  it("should keep the closed blocks' previews while the last one streams", () => {
    const closed = "```mermaid\nA\n```";
    const { result } = renderHook(() =>
      // An open fence can only ever be the last block: everything after it is
      // inside it. The two finished blocks above it keep their previews.
      useRenderedFences(`${closed}\n${closed}\n\`\`\`mermaid\nB`, true),
    );

    expect(result.current("mermaid", 1)?.defaultTab).toBe("preview");
    expect(result.current("mermaid", 4)?.defaultTab).toBe("preview");
    expect(result.current("mermaid", 7)).toEqual({
      kind: "mermaid",
      defaultTab: "code",
      isStreaming: true,
    });
  });

  it("should leave a block with no source line as code", () => {
    const { result } = renderHook(() => useRenderedFences(message, true));

    expect(result.current("mermaid", undefined)).toBeNull();
  });

  it("should leave a block as code when the language disagrees with the line", () => {
    const { result } = renderHook(() => useRenderedFences(message, true));

    expect(result.current("python", 1)).toBeNull();
  });

  it("should answer for no line at all when the call site has not opted in", () => {
    const { result } = renderHook(() => useRenderedFences(message, false));

    expect(result.current("mermaid", 1)).toBeNull();
  });
});
