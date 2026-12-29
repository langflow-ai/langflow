# Run in Langflow in the docs

`RunInLangflow` is a docs component that hands a flow JSON file over to the Langflow running on the reader's machine. Nothing is hosted: the docs only talk to `localhost`.

## Use it in a page

Put the flow file under `docs/static/files/`, and then add the component to any MDX page:

```mdx
import RunInLangflow from '@site/src/components/RunInLangflow';

<RunInLangflow source="/files/My_Flow.json" />
```

`source` is the only prop.

## What the reader gets

| State | When | What the component shows |
| --- | --- | --- |
| `idle` | Page load | **Run in Langflow** and **Download flow**. No request leaves the page. |
| `checking` | After the click | The button is disabled while the probe runs. The probe times out after 3 seconds. |
| `running`, Langflow imports by link | Langflow 1.15.0 or later answered | Langflow's import page opens in a new tab, where the reader confirms the import. The component shows the version and a link to the same page, for a browser that blocked the new tab. Nothing is downloaded. |
| `running`, older Langflow | An earlier version answered | The Langflow version, the downloaded file name, and an **Open Langflow** link. The reader drags the file into the Langflow window. |
| `unreachable` | Anything else | How to start Langflow, a **Try again** button, and the manual import guide. |

**Download flow** is a plain link, so it works with JavaScript blocked and in every state.

## How it's built

| File | Role |
| --- | --- |
| `docs/src/utils/langflow-local/constants.js` | Port, base URL, probe route, timeout, and the import route with the first version that serves it. |
| `docs/src/utils/langflow-local/client.js` | `probeLangflow()`. It has no React or DOM dependency and never throws. |
| `docs/src/utils/langflow-local/import-link.js` | `supportsImportByLink()` and `buildImportLink()`. Pure functions. |
| `docs/src/components/RunInLangflow/useRunInLangflow.ts` | The state machine. It probes on click, and then opens the import page or downloads the file. |
| `docs/src/components/RunInLangflow/index.tsx` | The buttons and messages. |

Anything else in the docs that needs to know whether Langflow is running can call `probeLangflow()` from `@site/src/utils/langflow-local`.

## Why the docs don't import the flow

The docs are served from another origin, and a page on another origin can't sign in to Langflow:

- Since Langflow 1.14.1, `GET /api/v1/auto_login` returns the session only as cookies. The response body carries no token.
- With the default `LANGFLOW_CORS_ORIGINS="*"`, Langflow turns credentials off for cross-origin requests, so the cookies are never sent.
- `POST /api/v1/flows/` without a session returns `403`.

`GET /api/v1/version` is public and read-only, so the probe uses it. Unlike `auto_login`, it creates no session on the server.

The probe runs on click, not on page load. Chrome asks for local network access when a public page calls `localhost`, and the prompt should follow the reader's click.

## One-click import

Langflow 1.15.0 and later serve `/import?url=`, a page that downloads a flow from a trusted origin and creates it after the reader confirms. The import runs in Langflow's own window, with the reader's session, so it also works when automatic sign-in is off. See `docs/features/import-flow-from-url.md`.

The hook reads the version from the probe. When the version qualifies, it opens `http://localhost:7860/import?url=<flow URL>` in a new tab.

The flow URL is always the address on the published site, built from `siteConfig.url`, because Langflow downloads the file itself and accepts only `docs.langflow.org` and `langflow.org`. On a local build or a preview, a flow file that isn't published yet reaches Langflow's import page and fails there with a download error. **Download flow** still works.

`LANGFLOW_IMPORT_MIN_VERSION` must match the release that ships the route.

The port is fixed at `7860`, the default for Langflow and Langflow Desktop. A reader on another port gets the `unreachable` message and imports the file manually.

## Test it

```bash
node --test docs/src/utils/langflow-local/client.test.mjs docs/src/utils/langflow-local/import-link.test.mjs
```

To check the component by hand, start Langflow on port `7860`, run `npm run start` in `docs/`, and open `/next/bundles-cleanlab`.
