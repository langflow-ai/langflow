import type { FolderType } from "@/pages/MainPage/entities";
import { isProjectNameTaken } from "../is-project-name-taken";

const project = (overrides: Partial<FolderType>): FolderType => ({
  id: "id",
  name: "name",
  description: "",
  parent_id: "",
  flows: [],
  components: [],
  owner_username: "me",
  is_owner: true,
  ...overrides,
});

describe("isProjectNameTaken", () => {
  const current = project({ id: "a", name: "Alpha" });
  const sibling = project({ id: "b", name: "Beta" });
  const shared = project({
    id: "c",
    name: "Gamma",
    owner_username: "other",
    is_owner: false,
  });
  const projects = [current, sibling, shared];

  it("is true for another project of the same owner", () => {
    expect(isProjectNameTaken(projects, current, "Beta")).toBe(true);
  });

  it("is false for the project's own current name", () => {
    expect(isProjectNameTaken(projects, current, "Alpha")).toBe(false);
  });

  it("is false for an empty or missing name", () => {
    expect(isProjectNameTaken(projects, current, "")).toBe(false);
    expect(isProjectNameTaken(projects, current, undefined)).toBe(false);
  });

  it("compares names exactly, like the backend", () => {
    expect(isProjectNameTaken(projects, current, "beta")).toBe(false);
    expect(isProjectNameTaken(projects, current, "Beta ")).toBe(false);
  });

  it("ignores projects owned by someone else", () => {
    expect(isProjectNameTaken(projects, current, "Gamma")).toBe(false);
  });

  it("checks a shared project against its own owner's projects", () => {
    const otherOwned = project({
      id: "d",
      name: "Delta",
      owner_username: "other",
      is_owner: false,
    });
    expect(isProjectNameTaken([...projects, otherOwned], shared, "Delta")).toBe(
      true,
    );
    expect(isProjectNameTaken([...projects, otherOwned], shared, "Beta")).toBe(
      false,
    );
  });

  it("treats projects without ownership fields as the user's own", () => {
    const legacy = project({
      id: "e",
      name: "Legacy",
      owner_username: undefined,
      is_owner: undefined,
    });
    const legacyOther = project({
      id: "f",
      name: "Old",
      owner_username: undefined,
      is_owner: undefined,
    });
    expect(isProjectNameTaken([legacy, legacyOther], legacy, "Old")).toBe(true);
  });
});
