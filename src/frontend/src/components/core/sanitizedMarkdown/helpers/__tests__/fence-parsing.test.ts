import { parseFencedBlocks } from "../fence-parsing";

describe("parseFencedBlocks", () => {
  it("should report a closed block when the fence has its pair", () => {
    const blocks = parseFencedBlocks(
      "before\n```mermaid\ngraph TD;A-->B\n```\nafter",
    );

    expect(blocks).toEqual([
      {
        line: 2,
        language: "mermaid",
        content: "graph TD;A-->B",
        isOpen: false,
      },
    ]);
  });

  it("should report the last block open while its closing fence is missing", () => {
    const blocks = parseFencedBlocks("```html\n<html><body><div");

    expect(blocks).toEqual([
      { line: 1, language: "html", content: "<html><body><div", isOpen: true },
    ]);
  });

  it("should keep earlier blocks closed when a later one is still open", () => {
    const blocks = parseFencedBlocks(
      "```svg\n<svg></svg>\n```\ntext\n```mermaid\ngraph TD;A",
    );

    expect(blocks.map((block) => [block.language, block.isOpen])).toEqual([
      ["svg", false],
      ["mermaid", true],
    ]);
  });

  it("should not let a fence inside a longer fence close the block", () => {
    const blocks = parseFencedBlocks("````html\n```\n<p>a</p>\n```\n````");

    expect(blocks).toEqual([
      {
        line: 1,
        language: "html",
        content: "```\n<p>a</p>\n```",
        isOpen: false,
      },
    ]);
  });

  it("should take only the first word of the info string, lowercased", () => {
    expect(parseFencedBlocks("```Mermaid title=plan\nA\n```")[0]).toEqual({
      line: 1,
      language: "mermaid",
      content: "A",
      isOpen: false,
    });
  });

  it("should not treat a fence with an info string as a closing fence", () => {
    const blocks = parseFencedBlocks("```mermaid\nA\n```js\nB\n```");

    expect(blocks).toEqual([
      { line: 1, language: "mermaid", content: "A\n```js\nB", isOpen: false },
    ]);
  });

  it("should return nothing for text with no fences", () => {
    expect(parseFencedBlocks("just prose with `inline` code")).toEqual([]);
  });

  it("should return an empty closed block for an empty fence", () => {
    expect(parseFencedBlocks("```html\n```")).toEqual([
      { line: 1, language: "html", content: "", isOpen: false },
    ]);
  });

  it("should handle a tilde fence and a 300kB body", () => {
    const body = "x".repeat(300_000);
    const blocks = parseFencedBlocks(`~~~svg\n${body}\n~~~`);

    expect(blocks).toHaveLength(1);
    expect(blocks[0].content).toHaveLength(300_000);
    expect(blocks[0].isOpen).toBe(false);
  });
  it("should report the opening fence line of every block, repeats included", () => {
    const blocks = parseFencedBlocks(
      "intro\n\n```mermaid\nX\n```\n\nagain\n\n```mermaid\nX\n```\n",
    );

    expect(blocks.map((block) => block.line)).toEqual([3, 9]);
    expect(blocks.map((block) => block.content)).toEqual(["X", "X"]);
  });
});
