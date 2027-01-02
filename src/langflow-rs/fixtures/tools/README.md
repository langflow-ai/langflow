# Fixture checkers

The fixture files are the specification of the engine (see `../README.md`). Their expected outputs are reviewed data. These scripts check an engine against them. They never write a fixture file.

Each checker runs one engine over the inputs of every case that the engine can run. It prints each case whose result differs from the expected output, with the case's name, its rule, what the engine gave and what the case expects. It ends with the number of cases and differences per section, and exits with 1 when a case differs.

| Script | Engine it checks | Files it checks |
| --- | --- | --- |
| `check.py` | the Python engine (`lfx.services.flow_operations`, and the restore fix check of `langflow.services.flow_history`) | every file except `backward_cases.json`, `editor_cases.json` and `replay_cases.json` |
| `check_editor.mjs` | the editor's TypeScript engine (`src/frontend/src/utils/flow-operations/`), for what only it has: backward operations, the editor's table rules and the edge fixes | `backward_cases.json`, `editor_cases.json` |

Both scripts run the Python and editor engines of the operation log stack, so run them from a checkout of its top branch, `oplog-history-ui`.

## Run them

`check.py` needs `lfx` and `langflow` importable. From the repository root, with its uv environment:

```bash
uv run python src/langflow-rs/fixtures/tools/check.py
```

`check_editor.mjs` needs the TypeScript engine bundled into one CommonJS file that exports `applyFlowOperations`, `graphsEqual`, `edgeFixes`, `fixesForEdges`, `withTableRowIds`, `withNodesTableRowIds` and `appendTableRows`. In `src/frontend`, with an entry file that exports them:

```bash
npx esbuild entry.ts --bundle --platform=node --format=cjs --outfile=ts_engine.cjs
```

```bash
node ../langflow-rs/fixtures/tools/check_editor.mjs ts_engine.cjs
```

## Compare the engines on real flows

`compare_engines.py` runs the Rust engine, through the Python binding, side by side with the Python engine on every starter project. Both engines must agree on hashes, violations, repair fixes, diffs and replay. Run it before the Python engine is deleted, in `src/lfx` of a checkout whose environment has both `lfx` and `lfx-native` installed:

```bash
uv run python ../langflow-rs/fixtures/tools/compare_engines.py ..
```

## Changes the other engines must follow

The Python and TypeScript engines are drafts. When a fixture changes, the checkers report the cases they do not meet yet.

Dec 5, 2026:

- Numbers follow the base branch, `release-1.14.0`, which stores what Python's `json` reads. `1` and `1.0` are different values, an integer keeps all its digits, and NaN and Infinity are kept.
- The rule `finite-numbers` is gone, with the violation `NON_FINITE_NUMBER` and the `check_values` option of validation. The fixture cases of that rule are deleted.
- The canonical form prints numbers as `canonical-numbers` says, not as JavaScript does (RFC 8785), and sorts keys by their bytes, not by UTF-16 code units. Graph hashes of graphs with such numbers or keys change.

Nov 16, 2026:

- The schema file is `model.json`, version 2. It has no `field_units` and no `whole_values`. Its keyed lists are `named` (was `natural`) and `table_input` (was `tables`).
- The diff writes only what changed. It diffs an object key by key, writes a keyed list item by item, and writes any other changed value whole. A client that changes keys together, such as `value` and `load_from_db`, sends them together. The rule `schema-units` is gone, and its cases follow `records-only-changes`.
- Renamed rules: `handle-*` to `edge-handle-*`, `list-item-missing-pos` to `keyed-list-positions`, `no-update-metadata` to `view-state-top-level`, `row-keys-stripped` to `table-input-row-keys-stripped`, `legacy-tables` to `legacy-table-inputs`, and `table-row-*` and `table-column-reserved` to `table-input-row-*` and `table-input-column-reserved`.
