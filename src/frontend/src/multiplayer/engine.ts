/**
 * The Operation Engine in the browser: the `lfx-native` WebAssembly binding of
 * the Rust engine, the same engine the server runs. The client and the server
 * must reach the same graph for the same batch, so the editor never applies or
 * diffs operations with code of its own.
 *
 * Every engine function takes and returns JSON text. Graphs stay text here, and
 * only the view parses them.
 */

import * as lfx from "lfx-native";
import wasmUrl from "lfx-native/lfx_native_bg.wasm?url";

export type Operation = Record<string, unknown> & { type: string };

/** What the engine refused, with its stable code. */
export class EngineRefusal extends Error {
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(message: string, code: string, details: Record<string, unknown>) {
    super(message);
    this.name = "EngineRefusal";
    // Keep `instanceof` working when the class is compiled to ES5.
    Object.setPrototypeOf(this, new.target.prototype);
    this.code = code;
    this.details = details;
  }
}

function refusalOf(error: unknown): EngineRefusal {
  if (error instanceof EngineRefusal) return error;
  const thrown = error as { message?: string; code?: string; details?: string };
  let details: Record<string, unknown> = {};
  try {
    details = thrown?.details ? JSON.parse(thrown.details) : {};
  } catch {
    details = {};
  }
  return new EngineRefusal(
    thrown?.message ?? String(error),
    thrown?.code ?? "FLOW_OPERATION_ERROR",
    details,
  );
}

function engineCall<T>(call: () => T): T {
  try {
    return call();
  } catch (error) {
    throw refusalOf(error);
  }
}

let loading: Promise<void> | null = null;

/**
 * Load the WebAssembly module once. The web build exports an `init` function
 * as its default export; the Node build (tests) is ready on import.
 */
export function loadEngine(): Promise<void> {
  if (!loading) {
    const init = (lfx as unknown as { default?: unknown }).default;
    // The module is fetched here, with an init object: the editor's global
    // fetch interceptor adds headers to every request and needs one.
    loading =
      typeof init === "function"
        ? (
            init as (input: {
              module_or_path: Promise<Response>;
            }) => Promise<unknown>
          )({
            module_or_path: fetch(wasmUrl, { headers: {} }),
          }).then(() => undefined)
        : Promise.resolve();
    loading.catch(() => {
      loading = null;
    });
  }
  return loading;
}

export type Applied = {
  /** The graph after the batch, as JSON text. */
  graph: string;
  /** The operations that undo the batch, to apply in this order. */
  undo: Operation[];
};

/** Apply a batch with every rule, as the server does. Throws `EngineRefusal`. */
export function applyBatch(graph: string, operations: Operation[]): Applied {
  const result = engineCall(() =>
    JSON.parse(
      lfx.apply(graph, JSON.stringify(operations), {
        forward: false,
        backward: true,
      }),
    ),
  ) as { flow_data: unknown; backward_operations: Operation[][] };
  return {
    graph: JSON.stringify(result.flow_data),
    // One list per operation; undo the last operation first.
    undo: [...result.backward_operations].reverse().flat(),
  };
}

/** Replay operations the server stored, with no rule. Throws `EngineRefusal`. */
export function replayBatch(graph: string, operations: Operation[]): string {
  const result = engineCall(() =>
    JSON.parse(lfx.replay(graph, JSON.stringify(operations), {})),
  ) as { flow_data: unknown };
  return JSON.stringify(result.flow_data);
}

/** The operations that turn `base` into `target`. Throws `EngineRefusal`. */
export function diffGraphs(base: string, target: string): Operation[] {
  return engineCall(() => JSON.parse(lfx.opsDiff(base, target))) as Operation[];
}

/**
 * `target` with its `auto` violations repaired against `base`. Throws
 * `EngineRefusal` when a violation needs the user.
 */
export function repairGraph(target: string, base: string): string {
  const result = engineCall(() => JSON.parse(lfx.repair(target, base))) as {
    flow_data: unknown;
  };
  return JSON.stringify(result.flow_data);
}

/** Whether two graphs are the same graph. */
export function sameGraph(left: string, right: string): boolean {
  if (left === right) return true;
  return engineCall(() => lfx.graphsEqual(left, right));
}
