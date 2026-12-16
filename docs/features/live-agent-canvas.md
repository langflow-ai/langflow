# Live canvas updates for outside agents

When an outside agent, such as a coding agent that uses `lfx-mcp`, edits a flow that is open in the Langflow UI, the canvas now shows each edit while the agent works. Before, the canvas showed the "Agent: …" banner during the work and painted the edits only once, after the work settled.

## Behavior

- The flow page polls `GET /api/v1/flows/{flow_id}/events`: every 5 seconds while no agent works, and every second while one works.
- Each poll that returns a new change event (any type except `flow_settled`) fetches the saved flow and applies it to the canvas without moving the view.
- The settle reload still runs at the end. It applies the final state and shows the summary toast, such as "Agent added 2 components, connected 1 connection".
- The canvas stays locked while the agent works, so a live reload cannot overwrite edits by the person watching.

Measured with `lfx-mcp` against a local server: the first edit appears together with the banner, up to 5 seconds after the agent saves it. The edits that follow appear about one second after they are saved.

## Design

The logic lives in `useAgentLiveRefresh` (`src/frontend/src/hooks/flows/use-agent-live-refresh.ts`), called from the flow page next to `useFlowEvents`.

- Each new change aborts the fetch of the previous one, and the response handler drops an aborted fetch. An older response never repaints over a newer one.
- The end of the run aborts any fetch in flight, so the settle reload is the last one to apply.
- A response for a flow the person has already left is dropped.
- A failed live fetch logs a warning only. The settle reload repeats the fetch and reports a failure.

## Cost

While an agent works, the page makes one extra `GET /api/v1/flows/{flow_id}` for each poll that returns a change, at most one a second. No requests are added while no agent works.

## Tests

- Jest: `src/frontend/src/hooks/flows/__tests__/use-agent-live-refresh.test.ts`.
- Playwright: `tests/core/features/flow-agent-events.spec.ts`, "should show each agent edit on the canvas while the agent is still working". It fails on the previous behavior, where the edit appeared only after the 10-second settle.
