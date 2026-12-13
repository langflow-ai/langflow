/** JSON with object keys sorted and undefined written as null: the text a save compares to decide the flow changed. */
export function customStringify(obj: unknown): string {
  if (typeof obj === "undefined") {
    return "null";
  }

  if (obj === null || typeof obj !== "object") {
    if (obj instanceof Date) {
      return `"${obj.toISOString()}"`;
    }
    return JSON.stringify(obj);
  }

  if (Array.isArray(obj)) {
    const arrayItems = obj.map((item) => customStringify(item)).join(",");
    return `[${arrayItems}]`;
  }

  const record = obj as Record<string, unknown>;
  const keys = Object.keys(record).sort();
  const keyValuePairs = keys.map(
    (key) => `"${key}":${customStringify(record[key])}`,
  );
  return `{${keyValuePairs.join(",")}}`;
}

export const sameValue = (a: unknown, b: unknown): boolean =>
  customStringify(a) === customStringify(b);
