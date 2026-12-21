# Multiplayer editor (synchronous model)

The flow editor sends each edit to the server as an operation batch and shows the edits of other sessions. It follows the synchronous model of the Concurrency Model doc: plain HTTP, one request at a time, and polling.

## When it is on

The editor joins the flow with `GET /api/v2/flows/{id}` when it opens a flow. The server answers 501 when it has no multiplayer (no PostgreSQL, or `LANGFLOW_FLOW_HISTORY_ENABLED` is off). The editor then keeps saving whole flows through `PATCH /api/v1/flows/{id}`, as before.

## Terms

| Term | Meaning |
| --- | --- |
| Session | One browser tab's connection to one flow. |
| Confirmed copy | The server's flow at the last revision the session applied. |
| Local copy | The confirmed copy, plus the batch in flight, plus the pending edits. The canvas shows it. |
| Edit | The operations that one capture of the canvas makes, with their inverses. |
| Failed-edits queue | The edits that no longer apply. The user applies one again, dismisses it, or copies the flow with them applied. |

## How it works

- **Capture.** 300 ms after the last user change, the session diffs the local copy against the canvas with the engine (`opsDiff`). The result is one pending edit. A canvas that breaks a rule only the user can fix stays unsent, and the save shows the problem.
- **Closed loop.** The session sends one batch at a time (`POST /api/v2/flows/{id}/ops`). Edits made while a batch is in flight wait, and go together in the next batch.
- **Poll.** Every 2 s (10 s in a hidden tab), the session reads `GET /api/v2/flows/{id}/revisions?after=R`. It applies the remote edits to the confirmed copy, and then applies its pending edits again (rebase). A pending edit that fails goes into the failed-edits queue.
- **Rejection (422).** The session catches up, and applies each edit of the batch again. It sends the edits that still apply in a new request. When nothing new arrived, each edit goes alone, and an edit refused alone fails.
- **Retries.** A batch with no answer (network error, 5xx, 429) goes again with the same `request_id`, with a growing wait.
- **Backup before sync.** When the poll answers `retention_gap: true`, the session saves its local copy as a new flow named `<name>_copy`, and joins the flow again.
- **Undo and redo.** Each edit keeps the engine's inverses, last operation first. An undo sends them as a new batch, so it writes back what this user saw. An undo that no longer applies goes into the failed-edits queue.
- **View state.** Remote edits do not change what belongs to the viewer: selection, sizes, and the template field keys that the engine lists as view state, such as refreshed `options`.
- **History preview.** While the history preview is open, the canvas shows the past. The session keeps syncing, and shows the local copy again when the preview closes.

Flow settings (name, description, folder, lock) still save through `PATCH /api/v1/flows/{id}`, without a graph.

## Restore and version activation

Restore and version activation still write the whole flow, and take `If-Match`. Every ops write changes the flow's version token, so the token from the flow load is stale after the first edit. In a session:

1. The session sends the user's own edits and catches up.
2. It reads the token with `GET /api/v1/flows/{id}`. It uses the token only when the flow's latest revision is the session's revision. Otherwise it catches up and reads again, three times at most.
3. The restore sends that token. A 409 means another session wrote in between. The preview stays open, and a message asks the user to look at the latest changes and restore again. The legacy conflict banner is not used, because it blocks every later save.
4. After the restore, the session reads the new revisions, and the canvas shows the restored flow.

A revision can break rules that new writes must follow. For example, a node from an older release has outputs with no `__pos__`. When a restore or activation is refused, the editor resends it once:

- For edge violations marked `manual`, the editor sends the edge fixes that the preview shows. This does not change.
- For violations marked `auto`, the editor first asks the user in the repair dialog. If the user selects **Restore with fixes**, the editor sends `repair_invalid_graph: true` (in the body for a restore, and as a query parameter for an activation). If the user selects **Cancel**, nothing is restored, and the preview stays open.

## Engine

The editor uses the Rust engine of the server through its WebAssembly binding, the `lfx-native` package in `src/langflow-rs/crates/lfwriter-wasm`. The frontend depends on it with a `file:` link. It is not published.

Build the package before you build or test the frontend. This needs the Rust toolchain of `src/langflow-rs` and `wasm-bindgen-cli` at the version of the `wasm-bindgen` crate:

```bash
npm --prefix src/langflow-rs/crates/lfwriter-wasm run build
```

The editor loads the WebAssembly module with its own `fetch` call. The editor's global fetch interceptor fails on a `fetch` call with no options, and the binding's own loader makes such a call.

## Code

- `src/frontend/src/multiplayer/session.ts`: the session.
- `src/frontend/src/multiplayer/engine.ts`: the engine calls.
- `src/frontend/src/multiplayer/transport.ts`: the HTTP calls.
- `src/frontend/src/multiplayer/canvas-view.ts`: the canvas, and the view-state merge.
- `src/frontend/src/multiplayer/use-multiplayer-session.ts`: starts the session on the flow page.
- `src/frontend/src/multiplayer/components/MultiplayerStatus.tsx`: the offline note and the failed-edits queue.
- `use-save-flow.ts`, `use-autosave-flow.ts`, `flowsManagerStore.ts`: saves, autosave and undo go to the session when one is live.

## Known gaps

- The poll answer has no `request_id`, so the session cannot tell its own batch apart in it (Client dedup in the spec). The session does not poll while a batch is in flight.
- The ops answer has no missed batches. After an answer, the session reads the revisions it missed.
- Long text fields (code, prompts) are last writer wins, with no multi-edit safety dialog.
- Presence (who else has the flow open) is not in this work.
