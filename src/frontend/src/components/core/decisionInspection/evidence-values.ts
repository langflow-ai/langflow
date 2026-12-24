/**
 * Readers shared by the decision evidence parsers. Each one returns `null` for
 * anything the backend did not send in the expected form, so a missing value
 * is never shown as false or zero.
 */

export type UnknownRecord = Record<string, unknown>;

export interface DecisionFailure {
  category: string;
  message: string;
}

export const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);

export const text = (value: unknown): string | null =>
  typeof value === "string" && value.trim() !== "" ? value : null;

export const finite = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

export const probability = (value: unknown): number | null => {
  const number = finite(value);
  return number !== null && number >= 0 && number <= 1 ? number : null;
};

export function failureOf(value: unknown): DecisionFailure | null {
  if (!isRecord(value)) return null;
  const category = text(value.category);
  if (category === null) return null;
  return { category, message: text(value.message) ?? "" };
}

// Results nest evidence a few levels down (outputs → message → decision);
// the caps keep a large unrelated payload from being walked in full.
const MAX_DEPTH = 5;
const MAX_VISITS = 500;

/**
 * The first record `parse` accepts in a component result, log list or trace
 * span output, searched breadth first so the outermost match wins.
 */
export function findFirstEvidence<T>(
  value: unknown,
  parse: (record: UnknownRecord) => T | null,
): T | null {
  let queue: unknown[] = [value];
  let visits = 0;
  for (let depth = 0; depth <= MAX_DEPTH && queue.length > 0; depth++) {
    const next: unknown[] = [];
    for (const item of queue) {
      if (++visits > MAX_VISITS) return null;
      if (Array.isArray(item)) {
        next.push(...item);
        continue;
      }
      if (!isRecord(item)) continue;
      const evidence = parse(item);
      if (evidence) return evidence;
      next.push(...Object.values(item));
    }
    queue = next;
  }
  return null;
}
