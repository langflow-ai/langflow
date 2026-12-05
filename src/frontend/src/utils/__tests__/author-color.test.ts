import { authorColor } from "../author-color";

describe("author colors", () => {
  it("provides 72 assignments for author colors", () => {
    const colors = Array.from({ length: 4096 }, (_, index) =>
      authorColor(`collaborator-${index}`),
    );

    expect(new Set(colors).size).toBe(72);
  });

  it("keeps the same assignment for opaque highlights and tinted avatars", () => {
    const opaque = authorColor("u-alice");

    expect(authorColor("u-alice", 0.14)).toBe(`${opaque.slice(0, -1)} / 0.14)`);
  });
});
