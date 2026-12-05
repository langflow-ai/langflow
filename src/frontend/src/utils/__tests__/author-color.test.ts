import { getAuthorColorToken } from "@/customization/utils/author-colors";
import { authorColor } from "../author-color";

jest.mock("@/customization/utils/author-colors");

describe("author colors", () => {
  beforeEach(() => jest.mocked(getAuthorColorToken).mockReturnValue(null));

  it("uses the edition's avatar color for opaque highlights", () => {
    jest
      .mocked(getAuthorColorToken)
      .mockReturnValue("--accent-emerald-foreground");

    expect(authorColor("u-alice")).toBe(
      "hsl(var(--accent-emerald-foreground))",
    );
  });

  it("tints the edition's avatar color without changing its token", () => {
    jest
      .mocked(getAuthorColorToken)
      .mockReturnValue("--accent-purple-foreground");

    expect(authorColor("u-alice", 0.1)).toBe(
      "color-mix(in srgb, hsl(var(--accent-purple-foreground)) 10%, transparent)",
    );
  });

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
