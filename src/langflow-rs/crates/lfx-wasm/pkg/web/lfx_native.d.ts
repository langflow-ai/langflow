/* tslint:disable */
/* eslint-disable */

/**
 * A flow graph that the engine keeps loaded, to apply or replay many
 * batches on it. A refused batch changes nothing.
 */
export class GraphState {
    free(): void;
    [Symbol.dispose](): void;
    /**
     * Apply a batch, with every rule. Returns what it did as JSON.
     * `options` is `{forward, backward}`, both false by default.
     *
     * # Errors
     *
     * The operations do not parse, or the engine refuses the batch.
     */
    apply(operations: string, options: any): string;
    /**
     * Load a graph given as JSON text.
     *
     * # Errors
     *
     * The graph does not parse, or breaks a structural rule.
     */
    constructor(flow: string);
    /**
     * Replay stored operations, with no rule. Returns what it did as JSON.
     * `options` is `{backward}`, false by default.
     *
     * # Errors
     *
     * The operations do not parse, or an operation cannot be carried out.
     */
    replay(operations: string, options: any): string;
    /**
     * The graph as JSON text.
     */
    toJson(): string;
}

/**
 * r" Rows with `new_rows` appended, each with a new id one position past the last.
 */
export function appendTableRows(rows: string, new_rows: string): string;

/**
 * Apply operations to a graph, with every rule. Returns `{"flow_data", ...}`
 * as JSON. `options` is `{forward, backward}`, and `forward` is true by default.
 *
 * # Errors
 *
 * The graph or the operations do not parse, or the engine refuses the batch.
 */
export function apply(flow: string, operations: string, options: any): string;

/**
 * r" A revision with a restore's fixes applied, after checking each one.
 */
export function applyRestoreFixes(revision_graph: string, stored: string, fixes: string): string;

/**
 * r" A node with ids on the tables it adds or changes relative to `previous`.
 */
export function assignChangedNodeTableRowIds(node: string, previous?: string | null, editor?: boolean | null): string;

/**
 * r" `target` with ids on the tables it adds or changes relative to `base`.
 */
export function assignChangedTableRowIds(base: string, target: string, editor?: boolean | null): string;

/**
 * r" Rows with the ids and positions a write needs. With `editor`, a gap with
 * r" no room left renumbers the table.
 */
export function assignRowIds(rows: string, previous?: string | null, editor?: boolean | null): string;

/**
 * r" A node being added, with ids on every table.
 */
export function assignTableRowIds(node: string, editor?: boolean | null): string;

/**
 * r" A JSON value in RFC 8785 canonical form.
 */
export function canonicalJson(value: string): string;

/**
 * r" The fixes that turn a revision's edges as read into the edges its preview shows.
 */
export function edgeFixes(read: string, shown: string): string;

/**
 * r" The part of the fixes that touches the given edges.
 */
export function fixesForEdges(fixes: string, edge_ids: string): string;

/**
 * r" The SHA-256 hex digest of a graph's canonical form.
 */
export function graphHash(flow: string): string;

/**
 * r" Whether two graphs are the same graph.
 */
export function graphsEqual(left: string, right: string): boolean;

/**
 * A new random edge id in the editor's format.
 */
export function newEdgeId(): string;

/**
 * A new random table row id in the editor's format.
 */
export function newTableRowId(): string;

/**
 * The node schema the engine reads, as JSON text.
 */
export function nodeSchema(): string;

/**
 * r" The operations that turn `base` into `target`, checked by replay.
 */
export function opsDiff(base: string, target: string): string;

/**
 * r" Rows in order, by `(__pos__, __id__)`, or as stored for a legacy table.
 */
export function orderedRows(rows: string): string;

/**
 * r#" Repair what has one fix. Returns `{"flow_data", "fixes"}`. It throws"#
 * r" when a rule only the client can fix is broken.
 */
export function repair(flow: string, base?: string | null): string;

/**
 * Replay stored operations on a graph, with no rule. Returns
 * `{"flow_data", ...}` as JSON. `options` is `{backward}`, false by default.
 *
 * # Errors
 *
 * The input does not parse, the graph breaks a structural rule, or an operation fails.
 */
export function replay(flow: string, operations: string, options: any): string;

/**
 * r" A flow whose top-level tables have their rows in order and without `__id__` and `__pos__`.
 */
export function stripFlowTableRowKeys(flow: string): string;

/**
 * r" Rows in order and without `__id__` and `__pos__`.
 */
export function stripRowKeys(rows: string): string;

/**
 * r" The names of a node's template fields whose value is a table.
 */
export function tableFields(node: string): string;

/**
 * r" Every rule a graph breaks, as a JSON list of violations.
 */
export function validate(flow: string, base?: string | null, check_values?: boolean | null): string;

/**
 * r" Whether two JSON values are the same value.
 */
export function valuesEqual(left: string, right: string): boolean;

export type InitInput = RequestInfo | URL | Response | BufferSource | WebAssembly.Module;

export interface InitOutput {
    readonly memory: WebAssembly.Memory;
    readonly __wbg_graphstate_free: (a: number, b: number) => void;
    readonly appendTableRows: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly apply: (a: number, b: number, c: number, d: number, e: number, f: number) => void;
    readonly applyRestoreFixes: (a: number, b: number, c: number, d: number, e: number, f: number, g: number) => void;
    readonly assignChangedNodeTableRowIds: (a: number, b: number, c: number, d: number, e: number, f: number) => void;
    readonly assignChangedTableRowIds: (a: number, b: number, c: number, d: number, e: number, f: number) => void;
    readonly assignRowIds: (a: number, b: number, c: number, d: number, e: number, f: number) => void;
    readonly assignTableRowIds: (a: number, b: number, c: number, d: number) => void;
    readonly canonicalJson: (a: number, b: number, c: number) => void;
    readonly edgeFixes: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly fixesForEdges: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly graphHash: (a: number, b: number, c: number) => void;
    readonly graphsEqual: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly graphstate_apply: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly graphstate_new: (a: number, b: number, c: number) => void;
    readonly graphstate_replay: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly graphstate_toJson: (a: number, b: number) => void;
    readonly newEdgeId: (a: number) => void;
    readonly newTableRowId: (a: number) => void;
    readonly nodeSchema: (a: number) => void;
    readonly opsDiff: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly orderedRows: (a: number, b: number, c: number) => void;
    readonly repair: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly replay: (a: number, b: number, c: number, d: number, e: number, f: number) => void;
    readonly stripFlowTableRowKeys: (a: number, b: number, c: number) => void;
    readonly stripRowKeys: (a: number, b: number, c: number) => void;
    readonly tableFields: (a: number, b: number, c: number) => void;
    readonly validate: (a: number, b: number, c: number, d: number, e: number, f: number) => void;
    readonly valuesEqual: (a: number, b: number, c: number, d: number, e: number) => void;
    readonly __wbindgen_export: (a: number) => void;
    readonly __wbindgen_add_to_stack_pointer: (a: number) => number;
    readonly __wbindgen_export2: (a: number, b: number) => number;
    readonly __wbindgen_export3: (a: number, b: number, c: number, d: number) => number;
    readonly __wbindgen_export4: (a: number, b: number, c: number) => void;
}

export type SyncInitInput = BufferSource | WebAssembly.Module;

/**
 * Instantiates the given `module`, which can either be bytes or
 * a precompiled `WebAssembly.Module`.
 *
 * @param {{ module: SyncInitInput }} module - Passing `SyncInitInput` directly is deprecated.
 *
 * @returns {InitOutput}
 */
export function initSync(module: { module: SyncInitInput } | SyncInitInput): InitOutput;

/**
 * If `module_or_path` is {RequestInfo} or {URL}, makes a request and
 * for everything else, calls `WebAssembly.instantiate` directly.
 *
 * @param {{ module_or_path: InitInput | Promise<InitInput> }} module_or_path - Passing `InitInput` directly is deprecated.
 *
 * @returns {Promise<InitOutput>}
 */
export default function __wbg_init (module_or_path?: { module_or_path: InitInput | Promise<InitInput> } | InitInput | Promise<InitInput>): Promise<InitOutput>;
