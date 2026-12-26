import { type ValuePath, valuePathKey } from "./value-path";

/**
 * Why a recorded value is not shown exactly as it was produced.
 *
 * - `redacted`: the value was masked. The tree never renders it.
 * - `truncated`: the value was shortened. `original_length` is the length
 *   before shortening, in characters for text or items for arrays.
 * - `unserializable`: the value could not be represented as JSON.
 */
export type ValueAnnotationKind = "redacted" | "truncated" | "unserializable";

/**
 * Sits beside a value rather than inside it, so a payload that happens to
 * contain a marker-like key or string cannot be mistaken for an annotation.
 * Field names follow the API response.
 */
export interface ValueAnnotation {
  path: ValuePath;
  kind: ValueAnnotationKind;
  original_length?: number | null;
}

export type ValueAnnotationIndex = ReadonlyMap<
  string,
  readonly ValueAnnotation[]
>;

export function indexValueAnnotations(
  annotations: readonly ValueAnnotation[] | null | undefined,
): ValueAnnotationIndex {
  const index = new Map<string, ValueAnnotation[]>();
  for (const annotation of annotations ?? []) {
    const key = valuePathKey(annotation.path);
    const existing = index.get(key);
    if (existing) existing.push(annotation);
    else index.set(key, [annotation]);
  }
  return index;
}
