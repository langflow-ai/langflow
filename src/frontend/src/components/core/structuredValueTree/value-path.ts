/**
 * A location inside a structured value. Object keys are strings and array
 * indexes are numbers, so `["0"]` (a key named "0") and `[0]` (the first item)
 * stay distinct. The root value has the empty path.
 */
export type ValuePathSegment = string | number;
export type ValuePath = readonly ValuePathSegment[];

const IDENTIFIER = /^[A-Za-z_$][\w$]*$/;

/**
 * Formats a path for display, for example `data.items[0].id`.
 *
 * Keys that are not plain identifiers (empty, dotted, spaced, or starting with
 * a digit) use bracket notation with a quoted key, such as `headers["x-id"]`,
 * so every path reads back to exactly one location. The root path formats as
 * an empty string.
 */
export function formatValuePath(path: ValuePath): string {
  let text = "";
  for (const segment of path) {
    if (typeof segment === "number") {
      text += `[${segment}]`;
    } else if (IDENTIFIER.test(segment)) {
      text += text ? `.${segment}` : segment;
    } else {
      text += `[${JSON.stringify(segment)}]`;
    }
  }
  return text;
}

/** A stable string key for a path, for maps and React keys. */
export function valuePathKey(path: ValuePath): string {
  return JSON.stringify(path);
}

export function isSameValuePath(
  left: ValuePath | null | undefined,
  right: ValuePath | null | undefined,
): boolean {
  if (!left || !right || left.length !== right.length) return false;
  return left.every((segment, index) => segment === right[index]);
}

/** True when `descendant` lies strictly below `ancestor`. */
export function isValuePathAncestor(
  ancestor: ValuePath,
  descendant: ValuePath | null | undefined,
): boolean {
  if (!descendant || descendant.length <= ancestor.length) return false;
  return ancestor.every((segment, index) => segment === descendant[index]);
}
