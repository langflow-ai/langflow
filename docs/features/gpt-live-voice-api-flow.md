# GPT-Live voice: how a call works today

This note shows the request path for a full-duplex voice call on branch `feat/gpt-live-voice-routes`. The browser (the Playground orb, or any other app) streams audio straight to OpenAI GPT-Live over WebRTC. Langflow never carries audio. It signs the session, runs the flow when GPT-Live hands a question off, and saves the turns GPT-Live answered by itself.

## Sequence

```mermaid
sequenceDiagram
    autonumber
    actor U as Caller
    participant B as Browser - Playground orb
    participant L as Langflow API
    participant F as Flow - Chat Input, Agent or LLM, Chat Output
    participant O as OpenAI GPT-Live

    Note over B: Click Talk live. getUserMedia opens the mic.
    B->>B: RTCPeerConnection, add mic track, open data channel oai-events, createOffer
    B->>L: POST /api/v1/voice/live/FLOW_ID/session  body: sdp
    L->>L: Check flow access, flow EXECUTE, deny is 404
    L->>L: Resolve OPENAI_API_KEY - variable, then env
    L->>O: POST /v1/live/sessions  model gpt-live-1.1, instructions, delegation client, transport webrtc sdp
    O-->>L: 201  session.id and answer sdp
    L-->>B: 201  same JSON
    B->>O: setRemoteDescription. Audio now flows Browser to OpenAI over WebRTC - SRTP

    rect rgb(235, 245, 255)
    Note over U,O: Turn the flow answers
    U->>O: speaks: where is order 456
    O-->>B: data channel: session.input_transcript.delta
    O-->>B: data channel: session.delegation.created  delegation.id only, no text
    O-->>U: filler audio: let me check
    B->>L: POST /api/v1/voice/live/FLOW_ID/delegate  body: text, session_id
    L->>L: Check flow access again
    L->>F: _run_flow_internal - same path as POST /api/v1/run, v1_run execution family
    F->>F: Message History loads earlier turns of this session_id
    F-->>L: Chat Output text, user and AI rows saved to the message table
    L-->>B: 200  text
    B->>O: data channel: session.commentary.append  delegation_id, content
    O-->>U: speaks the answer
    end

    rect rgb(240, 255, 240)
    Note over U,O: Turn GPT-Live answers by itself - greeting, small talk
    U->>O: speaks: hi, I am Jai
    O-->>B: input and output transcript deltas, no delegation
    O-->>U: speaks: Hi Jai
    Note over B: When the next user turn starts, or the call ends
    B->>L: POST /api/v1/voice/live/FLOW_ID/transcript  body: session_id, user_text, agent_text
    L->>L: Check flow access, save 2 message rows
    L-->>B: 204
    end

    Note over U,O: Barge-in - the caller talks over the answer. GPT-Live stops speaking by itself. No Langflow call.
    B->>O: data channel: session.close, then close the peer connection after 2 seconds
```

## Routes and bodies

All three routes are on `router = APIRouter(prefix="/voice/live")` in `src/backend/base/langflow/api/v1/voice_live.py`. Each one accepts a logged-in user or the `x-api-key` header, and checks flow `execute` access before doing anything else. A flow the caller cannot use answers 404.

| Step | Request | Body | Response |
|---|---|---|---|
| Sign the session | `POST /api/v1/voice/live/{flow_id}/session` | `{"sdp": "v=0..."}` (max 64,000 chars) | `201` OpenAI's JSON: `{"session": {"id": "live_..."}, "transport": {"type": "webrtc", "sdp": "..."}}` |
| Run the flow | `POST /api/v1/voice/live/{flow_id}/delegate` | `{"text": "where is order 456", "session_id": "<playground session>"}` | `200 {"text": "Your order 456 is delayed..."}` |
| Save a non-flow turn | `POST /api/v1/voice/live/{flow_id}/transcript` | `{"session_id": "...", "user_text": "hi", "agent_text": "Hi Jai!"}` | `204` |

Langflow's call to OpenAI:

```
POST https://api.openai.com/v1/live/sessions
Authorization: Bearer <OPENAI_API_KEY, server side only>
{
  "session": {"model": "gpt-live-1.1", "instructions": "...delegate every business question...", "delegation": {"type": "client"}},
  "transport": {"type": "webrtc", "sdp": "<browser offer>"}
}
```

Data channel events the browser uses (`oai-events`):

| Direction | Event | Used for |
|---|---|---|
| OpenAI to browser | `session.input_transcript.delta` | Caller's words, which the delegate call sends as `text` |
| OpenAI to browser | `session.output_transcript.delta` | Agent's words, shown on the orb and saved by `/transcript` |
| OpenAI to browser | `session.delegation.created` | Start of a flow turn. Carries `delegation.id` only. |
| OpenAI to browser | `session.closed` | End of call, with usage |
| Browser to OpenAI | `session.commentary.append` | The flow's answer for GPT-Live to speak |
| Browser to OpenAI | `session.close` | Hang up |

## Protocols

| Hop | Protocol |
|---|---|
| Browser to Langflow | HTTPS JSON |
| Langflow to OpenAI (session create) | HTTPS JSON |
| Browser to OpenAI (audio) | WebRTC media, Opus over SRTP |
| Browser to OpenAI (events) | WebRTC data channel `oai-events`, JSON messages |

## Errors

| Case | Answer |
|---|---|
| No OpenAI key in the variable or env | `400 {"code": "api_key_missing"}` |
| Model provider policy blocks OpenAI | `403` with the policy code |
| OpenAI rejects the session | `502 {"code": "gpt_live_rejected", "status": ..., "message": ...}` |
| OpenAI unreachable | `502 "Could not reach GPT-Live"` |
| Flow missing or not yours | `404` |
