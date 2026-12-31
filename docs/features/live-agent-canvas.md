# Live canvas updates and finish notices for outside agents

When an outside agent, such as a coding agent that uses `lfx-mcp`, edits a flow that is open in the Langflow UI, the canvas now shows each edit while the agent works, and marks the component it changed for three seconds: a ring in the Assistant's purple-to-pink gradient and an "Agent" tab on its top edge. Before, the canvas showed an "Agent: …" text banner during the work and painted the edits only once, after the work settled. The banner is gone. While the agent works, and until its work settles, a pill below the flow toolbar says "The agent is editing this flow" with the latest change, so a person who tries to drag a component knows why the canvas does not respond.

## Behavior

- The flow page polls `GET /api/v1/flows/{flow_id}/events`: every 5 seconds while no agent works, and every second while one works.
- Each poll that returns a new change event (any type except `flow_settled`) fetches the saved flow and applies it to the canvas. When the agent stops adding components (its next change is not an addition), the canvas zooms to fit once every component of the flow is measured, so everything it placed is in view before the connections arrive; when its work ends on an addition, the reload after the work settles does that fit. Other changes keep the view where it is.
- The settle reload still runs at the end. It applies the final state and shows the summary toast, such as "Agent added 2 components, connected 1 connection".
- The canvas stays locked while the agent works, so a live reload cannot overwrite edits by the person watching.
- The lock starts with the first event, after the agent's first save. An edit the person made before that and has not saved, or a save the server refused in the meantime, stays on the canvas: neither reload repaints it (`mayRepaintAgentChange`, which waits for queued saves first). The person sees "A newer version of this flow is available", and Review changes lists their edit and the agent's change. Taking the agent's change to a component keeps where the person moved it, unless the agent moved it too.
- Each repaint compares the canvas before and after: a component that is new, has a field value that changed, or is an end of a new connection gets the mark (`agentTouchedNodeIds`, `useAgentActivityStore`). A move alone does not count. The mark fades three seconds after the agent's last change to that component, and clears when the person opens another flow.
- The mark uses the Assistant tokens `--accent-assistant-purple` and `--accent-assistant-brand`. Two CSS classes on the node (`.generic-node-div.agent-touched-node`) outrank its own shadow and border utilities; the node's transition fades the glow in and out. CSS has no gradient border, so a masked `::before` draws the ring over the node's own border. The node also carries `data-agent-touched`.
- The "Agent" tab (`agent-touched-badge`, translated as `agentActivity.badge`) has the same gradient. Its text is black on the light theme and white on the dark theme, where the gradient is mixed to 75% so white text keeps a 4.5:1 ratio (about 4.9:1 on purple, 5.7:1 on pink; black on the light gradient is about 7.1:1 and 6.1:1). axe skips contrast over a gradient, so the Playwright spec works out the ratio for each gradient stop in both themes.
- A `role="status"` region, visually hidden, holds the latest event summary ("Agent: Added TextInput") while the agent works.
- `AgentWorkingPill` shows the same summary to sighted users, with a lock icon and "The agent is editing this flow" (`agentActivity.working`). It uses the Agent tab's gradient and text colors (4.5:1 in both themes), sits below the flow toolbar at most 36rem wide with the summary truncated, ignores the pointer, and is `aria-hidden` so screen readers hear the status region only once.

Measured with `lfx-mcp` against a local server: the first edit appears up to 5 seconds after the agent saves it. The edits that follow appear about one second after they are saved.

## Design

The logic lives in `useAgentLiveRefresh` (`src/frontend/src/hooks/flows/use-agent-live-refresh.ts`), called from the flow page next to `useFlowEvents`.

- Each new change aborts the fetch of the previous one, and the response handler drops an aborted fetch. An older response never repaints over a newer one.
- The end of the run aborts any fetch in flight, so the settle reload is the last one to apply.
- A response for a flow the person has already left is dropped.
- A failed live fetch logs a warning only. The settle reload repeats the fetch and reports a failure.

## Finish notice

On any signed-in page, Langflow tells the person when an outside agent finished its work on one of their flows: "The agent finished its work on "<flow name>"". The notice does not name the agent. The flow list refreshes at the same time, so a flow the agent created shows up without a reload.

- Each `POST /api/v1/flows/{flow_id}/events` records the user who sent it, in a `user_id` column of the event store. A store written by an older version gets the column when the service starts. Two workers that add it at the same time are fine.
- Work on a flow ends with a `flow_settled` event (`notify_done`, `create_flow_from_spec`, `update_flow_from_spec`, `restore_flow_version`), or 30 seconds after the last event. The canvas settles after 10 seconds, but a model can pause that long between two calls, so the notice waits longer.
- `GET /api/v1/flows/events/finished?since=<server time>` returns `{flows: [{id, name, finished_at}], now}` for the current user. Without `since`, it returns only `now`, so a page that opens announces nothing older than a few seconds. `now` trails the server clock by 10 seconds, because an event can commit up to the store's busy timeout after its timestamp; the page drops ends it has already shown. A flow that no longer exists is left out: `create_flow_from_spec` deletes the flow when it fails, after posting `flow_settled`. The name comes only from flows the user owns; other flows get `name: null` and a notice without a name.
- `useAgentFinishedNotices` (`src/frontend/src/hooks/flows/use-agent-finished-notices.ts`), mounted in `AppAuthenticatedPage`, polls that route every 5 seconds while the tab is visible. It skips the flow open on screen, whose canvas already shows a summary toast. It shows one notice per finished flow.

Measured with `lfx-mcp`: with the flow list open, `create_flow_from_spec` showed the notice and the new flow in the list about 5 seconds later. An edit with no `notify_done` is announced 30 to 35 seconds later: 30 seconds of quiet plus the next poll.

## Runs on the canvas

When the flow's owner runs it through `POST /api/v1/run/{flow}`, as an agent's `run_flow` does, and the flow is open in a tab in view, the canvas shows the run as it shows a run started in the UI: each component turns to running, then to its duration or its error, and the build toast reports the result.

- The flow page's `useWebhookEvents` subscribes to `GET /api/v1/webhook-events/{flow}` (SSE) while its tab is in view, and also while hidden when the flow has a Webhook component, as before. Each open stream holds one of the browser's connections, so a hidden tab without a Webhook lets go.
- `/run` mirrors the run only when the caller owns the flow and the flow has a subscriber (`_shows_on_open_canvas`), so another caller's inputs and outputs never reach the owner's screen.
- With `stream=true`, a `CanvasMirrorQueue` puts every event on the caller's stream unchanged and copies `build_start`, `end_vertex` and `build_end` to the SSE. The stream's `end` and `error` become the canvas verdict `{"run_id", "success"}`; the stream's own `end` carries the result, which the UI would read as a failure. Without streaming, the run gets a mirror-only event manager, and the route reports the verdict when the run returns or fails.
- The server sends a heartbeat every 30 seconds while idle. A proxy (the Vite dev proxy, for one) can keep a dead stream looking open after the server restarts, so the page reconnects after 45 seconds without any event, and retries 5 seconds after the server closes the stream.
- The SSE subscribers live in each worker's memory, as for webhooks. With several workers or replicas, a run that lands on another worker than the canvas's stream does not show.

## Open flows

An agent can ask which flows the person has open in the UI, so "this flow" or "the flow on my screen" needs no guessing.

- The flow page's poll of `GET /api/v1/flows/{flow_id}/events` sends `visible` (the tab is in view). Each poll records the user, the flow, the time and `visible` in a `flow_viewers` table of the event store, written at most every 4 seconds per tab and worker unless `visible` changes.
- `GET /api/v1/flows/events/open` returns the user's flows polled in the last 15 seconds, the one in view first: `{flows: [{id, name, on_screen, seen_seconds_ago}]}`. Other users' tabs are never listed, and a deleted flow is left out. `name` is `null` for a flow the user does not own, such as a shared flow whose access ended while its tab was open.
- The `lfx-mcp` tool `get_open_flows` (group `builder`, read-only) calls that route. With no flow open, it says to ask the person or call `list_flows`. Against an older Langflow without the route, it says the server cannot tell.

## Open a page

When the person asks an agent to go somewhere in the UI, such as "open settings" or "take me to model providers", the agent opens that page in the Langflow tab the person has in view.

- The `lfx-mcp` tool `open_page(destination, flow_id="")` (group `builder`, idempotent, not read-only) sends `POST /api/v1/flows/events/navigation` with `{page, flow_id}`, where `page` is the tool's `destination`: one name from a fixed list: `flows`, `flow`, `components`, `project_mcp_server`, `files`, `knowledge_bases`, `datasets`, `evaluations`, `settings` (general), `global_variables`, `model_providers`, `database_providers`, `mcp_servers`, `connections`, `triggers`, `mcp_client`, `api_keys`, `shortcuts`, `messages`. Only `flow` takes `flow_id`, and only for a flow the user owns; anything else answers 422 or 404. A request never carries an address, so it cannot send the browser off Langflow.
- Every signed-in tab in view polls `GET /api/v1/flows/events/navigation` every 3 seconds (`useAgentNavigation`). The first tab to `POST .../navigation/{id}/claim` gets the request; any other tab gets 409 and stays where it is. The browser maps the name to its route (`agentPagePath`), opens it with the router, and shows "The agent opened this page". A page this Langflow does not serve (Evals off, file management off) is claimed as `unavailable` and the tab stays put. Leaving a flow with unsaved changes still asks the person first.
- The request lives 10 seconds in a `navigation_requests` table of the event store. The tool polls `GET .../navigation/{id}` and answers `opened`, `unavailable`, or `expired` (no tab in view took it), with a note on what to tell the person. An expired request can no longer be taken, so a tab brought to the front later never jumps to an old page.
- Requests belong to the user who made them; another user's request is 404.

## Event store

The events, the open flows, and the page requests live in the event store, and every record is short-lived (60 seconds for events and viewers, 20 for a page request).

- By default, each replica keeps the store in a SQLite file under its `LANGFLOW_CACHE_DIR` (`FlowEventsService`). The workers of one replica share it, but another replica does not see it.
- With `LANGFLOW_CACHE_TYPE=redis`, the store lives in that Redis (`RedisFlowEventsService`, keys `langflow:flow_events:*`, each with its own TTL), so every replica sees the same records. Only the first tab can claim a page request, across replicas too, through a `WATCH` transaction. Redis uses `LANGFLOW_REDIS_URL`, or the Redis host, port, and database.
- The routes call the store in a worker thread, so a Redis round trip does not block the event loop.

## Cost

While an agent works, the page makes one extra `GET /api/v1/flows/{flow_id}` for each poll that returns a change, at most one a second. No requests are added while no agent works.

Each flow-page poll now also writes its viewer row, at most every 4 seconds per tab and worker, in the event store. The finish notice adds one `GET /api/v1/flows/events/finished` every 5 seconds per visible signed-in tab. Opening pages adds one `GET /api/v1/flows/events/navigation` every 3 seconds per visible signed-in tab, which reads only the event store. Besides the sign-in check every request makes, it reads only the event store (60-second records); it reads the flow table only when work finished, to get the names.

## Tests

- Backend: `src/backend/tests/unit/test_flow_events_service.py` (finish rules, per-user isolation, older store, two workers, polls from many threads), `src/backend/tests/unit/test_flow_events_redis.py` (the Redis store, two replicas on one Redis) and `src/backend/tests/unit/api/v1/test_flow_events.py` (login, first call, names, other users).
- Jest: `src/frontend/src/hooks/flows/__tests__/use-agent-finished-notices.test.ts`.
- Jest: `src/frontend/src/hooks/flows/__tests__/use-agent-live-refresh.test.ts`.
- Open a page: `src/backend/tests/unit/api/v1/test_agent_navigation.py`, `src/lfx/tests/unit/mcp/test_navigation_tool.py`, `src/frontend/src/hooks/flows/__tests__/use-agent-navigation.test.ts`, and the Playwright spec `tests/core/features/agent-navigation.spec.ts` (one page, several pages in a row, a flow by id, one tab only).
- Playwright: `tests/core/features/flow-agent-events.spec.ts`. "should show each agent edit on the canvas while the agent is still working" fails on the previous behavior, where the edit appeared only after the 10-second settle. "should tell the person the agent finished, on any page" fails without the notice.
