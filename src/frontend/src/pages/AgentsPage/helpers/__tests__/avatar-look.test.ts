import {
  AGENT_PICTURES,
  pictureUrl,
  resolvePicture,
  seededPicture,
} from "../../components/avatar-pictures";

describe("agent avatar pictures", () => {
  it("offers the 54 illustrated people from the user profile", () => {
    expect(AGENT_PICTURES).toHaveLength(54);
    expect(AGENT_PICTURES[0]).toBe("People/People Avatar-01-01.svg");
    expect(AGENT_PICTURES[53]).toBe("People/People Avatar-02-27.svg");
  });

  it("seeds a stable picture per agent from the offered set", () => {
    const picture = seededPicture("agent-123");
    expect(seededPicture("agent-123")).toBe(picture);
    expect(AGENT_PICTURES).toContain(picture);
  });

  it("prefers a stored picture and ignores unsafe or malformed values", () => {
    expect(resolvePicture("x", "People/People Avatar-01-05.svg")).toBe(
      "People/People Avatar-01-05.svg",
    );
    expect(resolvePicture("x", "../../etc/passwd")).toBe(seededPicture("x"));
    expect(resolvePicture("x", null)).toBe(seededPicture("x"));
  });

  it("builds the profile picture URL with encoded path segments", () => {
    expect(pictureUrl("People/People Avatar-01-05.svg")).toMatch(
      /files\/profile_pictures\/People\/People%20Avatar-01-05\.svg$/,
    );
  });
});
