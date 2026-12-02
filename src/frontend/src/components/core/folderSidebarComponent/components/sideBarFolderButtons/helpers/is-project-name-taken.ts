import type { FolderType } from "@/pages/MainPage/entities";

const sameOwner = (a: FolderType, b: FolderType): boolean =>
  (a.is_owner ?? true) === (b.is_owner ?? true) &&
  (a.owner_username ?? null) === (b.owner_username ?? null);

/**
 * Whether renaming `project` to `name` would collide with another project of
 * the same owner.
 *
 * Mirrors the backend rename check, which compares the exact name against the
 * owner's other projects and answers 409. Projects shared by someone else are
 * ignored here because their names do not block the rename. The backend 409
 * stays the source of truth for anything this list cannot see.
 */
export function isProjectNameTaken(
  projects: FolderType[],
  project: FolderType,
  name: string | undefined,
): boolean {
  if (!name || name === project.name) {
    return false;
  }
  return projects.some(
    (other) =>
      other.id !== project.id &&
      other.name === name &&
      sameOwner(other, project),
  );
}
