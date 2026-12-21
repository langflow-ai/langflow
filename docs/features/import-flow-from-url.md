# Import a flow from a link

The `/import` route lets a link on Langflow's own sites hand a flow to a running Langflow instance. The reader confirms the import, and Langflow creates the flow with the reader's own session.

```
http://localhost:7860/import?url=https%3A%2F%2Fdocs.langflow.org%2Ffiles%2FMy_Flow.json
```

## Why a route in the frontend

A page on another origin can't create a flow through the API. Since #16870, `/api/v1/auto_login` returns the session only as cookies, and the browser doesn't send those cookies on a request that another site makes. The Langflow frontend is the only place that has both the session and the reader's attention, so the import happens there.

## Behavior

| Link | Result |
|---|---|
| `url` on a trusted origin, file is a flow | Shows the flow name, the full source URL, and the component count. Creates the flow only when the reader selects **Import flow**, and then opens it. |
| `url` missing, malformed, or on another origin | Shows an error. Langflow never requests the URL. |
| File can't be downloaded | Shows an error and **Retry**. |
| File isn't a flow, is a component, or is larger than 10 MB | Shows an error. Nothing can be imported. |
| Reader isn't signed in | Sign-in opens first and returns to the same link. |

## Security model

A link to this route can come from any website, so the route treats the `url` parameter as untrusted input.

- **Closed list of origins.** `TRUSTED_FLOW_IMPORT_ORIGINS` in `src/frontend/src/utils/flow-import-url.ts` holds `https://docs.langflow.org`, `https://www.langflow.org`, and `https://langflow.org`. The check compares the parsed origin, so a lookalike host, another port, plain HTTP, or a URL with credentials doesn't pass.
- **Nothing happens without a click.** Opening the link only downloads and displays the flow. A flow can contain code, so the page says so and shows where the file comes from.
- **The download carries nothing.** The request sends no cookies and no referrer, and a redirect fails it, so a trusted origin can't forward the request to an untrusted one.
- **The file is validated before it's offered.** It must be a JSON object with `data.nodes` and `data.edges`, and it must not be a component.

To trust another origin, add it to `TRUSTED_FLOW_IMPORT_ORIGINS`. The source must serve the file with `Access-Control-Allow-Origin`, because the browser downloads it.

## Files

| File | Role |
|---|---|
| `src/frontend/src/utils/flow-import-url.ts` | `parseFlowImportUrl` and `fetchFlowFromUrl`. Pure, no React. |
| `src/frontend/src/pages/ImportFlowPage/hooks/use-flow-from-url.ts` | Turns the `url` parameter into `rejected`, `loading`, `ready`, or `failed`. |
| `src/frontend/src/pages/ImportFlowPage/index.tsx` | The confirmation page. Creates the flow through `useAddFlow`, the same path templates use. |
| `src/frontend/src/routes.tsx` | Registers `import` under the authenticated layout. |

Two existing files change so the route works:

- `components/authorization/authGuard/index.tsx` keeps the query string in the sign-in redirect. Before, it kept only the path, so the `url` parameter was lost when sign-in was required.
- `controllers/API/api.tsx` treats the trusted origins as external. Langflow's fetch interceptor adds its own headers to every request it doesn't list as external, and those headers turn a cross-origin download into a preflighted request that a static host rejects.

## Tests

```bash
cd src/frontend
npx jest src/utils/__tests__/flow-import-url.test.ts src/pages/ImportFlowPage src/components/authorization/authGuard
npx playwright test tests/core/features/import-flow-from-url.spec.ts
```

The end-to-end spec mocks the source, so it doesn't depend on the published docs site.
