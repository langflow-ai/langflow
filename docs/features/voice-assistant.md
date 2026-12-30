# Voice assistant

The voice assistant controls the Langflow UI by speech.
It is a separate feature from the playground's voice mode, which talks to a flow.

## Turn it on

The assistant needs both of these. If either is missing, the page has no orb, and with the flag off every route returns `404`.

- The operator sets `LANGFLOW_VOICE_CONTROLL=true`. The default is `false`.
- The user turns on a model with the **voice assistant** tag in **Settings** > **Model Providers**.

## Architecture

```mermaid
sequenceDiagram
  participant B as Browser
  participant L as Langflow server
  participant O as OpenAI
  B->>L: POST /api/v1/voice-control/sessions (WebRTC offer, screen context, history)
  L->>O: POST /live/sessions (offer, instructions, tools, API key)
  O-->>L: WebRTC answer
  L-->>B: WebRTC answer
  B<<->>O: Audio and events over WebRTC
  O->>B: Function call
  B->>B: Screen tool (open page, click, type, canvas)
  B->>L: Flow tool: POST /api/v1/voice-control/tools/{name}
  L-->>B: Result
  B->>O: Function result
```

- `gpt-live-1.2` holds the conversation in full duplex. It delegates every action to `gpt-6.1-terra`, which picks the tools.
- The API key stays on the server. The server only trades the WebRTC offer for the answer, so audio doesn't pass through Langflow and no replica holds a session.
- Flow tools reuse the `lfx` MCP toolkit with the user's own access. Screen tools run in the tab.
- Before a server-side edit, the browser saves the open flow. If that save conflicts, the tool refuses. After the edit, the canvas shows the new version, with an undo snapshot.

| Part | Location |
| --- | --- |
| Catalog and credentials | `src/lfx/src/lfx/base/models/voice_constants.py`, `voice_provider.py` |
| Prompts, tools, session | `src/backend/base/langflow/voice_control/` |
| Routes | `src/backend/base/langflow/api/v1/voice_control.py` |
| Orb, session, wake phrase | `src/frontend/src/components/core/voiceControl/` |
| State | `src/frontend/src/stores/voiceControlStore.ts` |

## Behavior

### States

| State | Orb | Provider session |
| --- | --- | --- |
| Asleep | Small and dimmed | None |
| Connecting | Closed petals, light circling the glass | Opening |
| Awake | Open and lit, moves with the voice | Open and billed |

The orb has no text. A screen reader gets the state from a visually hidden status region.

### Wake phrase

- The browser's `SpeechRecognition` listens for "hey assistant" while the assistant sleeps, the tab is visible, and the microphone is allowed. Langflow asks for the microphone once.
- A recognizer understands one language. Two run on the same microphone track: `en-US` hears the phrase, and the browser's language hears the request. An English browser runs one. A browser that can't share the track runs only `en-US`, and the person speaks the request after the orb lights up.
- The match also accepts forms such as `ei assistente`. See `wake-phrase.ts`.
- What follows the phrase becomes the first request only if the recognizer of the browser's language also heard the phrase.
- One window listens at a time, through a Web Lock, so two windows don't both open a session.
- On-device recognition isn't used. In Chrome 159 it reported speech but never returned text, which left the phrase unheard.

### Introduction

A hint next to the orb introduces the assistant when a voice model is on. Closing it, using the assistant, or hiding the orb sets `langflow-voice-discovered` in `localStorage`, and the hint doesn't return.

![The hint next to the sleeping orb](../static/img/voice-assistant-hint.png)

### Ending a session

- Five seconds with no speech from either side ends the session.
- Work, a running flow, or a pending confirmation keeps it open for up to two minutes without any sign of life. A forgotten session therefore stops billing.
- Two minutes in a hidden tab, or closing the page, also ends the session.
- One window at a time holds a session, through a second Web Lock. A click takes the session over from another window. The wake phrase doesn't.
- The last 12 turns go into the next session as text, so the conversation continues. They are cleared when the page unloads.

### Confirmation

- The server marks destructive tools and returns `409 review_required` until the call carries the approval. One review shows at a time: a second request is refused until the person answers the first. Removing or disconnecting a component is exempt only in the flow on the canvas, where the person can undo it.
- In the browser, a click on a control whose test ID or style is destructive also waits for approval. A control that neither one gives away, such as the last step of a deployment, sets `data-consequential`.
- The model can't approve on its own. An approval by voice counts only if the person started a new utterance after the confirmation appeared.

### Which flow a request changes

A request keeps the flow that was open when the person made it, even if they open another one while the assistant works. It follows the assistant when the assistant itself opens a flow.
If the person edits the canvas while a server-side edit runs, their work stays and the conflict dialog offers the other version.

### Secrets

The screen reader leaves out the values of password, key, and token fields, and text that looks like a key. `get_component_info` masks every field that the UI masks. The server also hides text that looks like a key in every flow tool result and error, through `langflow/voice_control/redact.py`. The assistant refuses to type into those fields.

## Decisions

- **Browser holds the WebRTC call.** A server relay would add latency and tie a conversation to one replica.
- **Wake phrase in the browser.** Listening through the voice model would bill every idle minute.
- **Only full-duplex models qualify.** Turn-based speech models can't listen while a tool runs. The catalog is a list, so another provider's full-duplex model can join it.

## Limits

- `/api/v1/voice-control` isn't in the OpenAPI schema. Any client that authenticates and speaks WebRTC can use it for flow tools. Screen tools need the UI.
- Desktop webviews may lack a working `SpeechRecognition`. There, a click starts the assistant.

## Tests

- `src/backend/tests/unit/api/v1/test_voice_control.py`
- `src/backend/tests/unit/test_voice_control_tools.py`
- `src/lfx/tests/unit/base/models/test_voice_models.py`
- `src/frontend/src/components/core/voiceControl/__tests__/`
- `src/frontend/tests/core/features/voice-control.spec.ts` runs the full client over a real WebRTC channel against a fake provider in the page, so it bills nothing.
