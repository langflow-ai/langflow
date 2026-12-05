"""Voice providers behind the Voice Agent node's "Voice Provider" dropdown.

Every provider gives the browser the same contract: it posts a WebRTC SDP offer and
gets an SDP answer, then streams audio straight to the provider. Langflow never
carries audio. Its server attaches to the same call on a control channel, hands each
question to the flow and saves the call's turns, so an app works unchanged when the
flow switches provider. A provider is one class here plus one dropdown entry.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
import websockets
from lfx.components.models_and_agents.voice_agent import GPT_LIVE_PROVIDER
from lfx.log import logger

GPT_LIVE_SESSIONS_URL = "https://api.openai.com/v1/live/sessions"
GPT_LIVE_ATTACH_URL = "wss://api.openai.com/v1/live/sessions/{session_id}/attach"
NO_QUESTION_REPLY = "Sorry, I didn't catch that. Could you say it again?"

Ask = Callable[[str], Awaitable[str]]
SaveTurn = Callable[[str, str], Awaitable[None]]


class VoiceProviderError(Exception):
    """The provider refused or could not be reached; ``status_code``/``detail`` go to the client."""

    def __init__(self, status_code: int, detail: Any):
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


@dataclass
class VoiceCallStart:
    session_id: str
    # The provider's own JSON, returned to the browser unchanged (it holds the SDP answer).
    answer: dict[str, Any]


class VoiceProvider(Protocol):
    async def start(self, *, sdp: str, model: str, instructions: str, key: str) -> VoiceCallStart:
        """Open the call from the browser's SDP offer."""

    async def control(self, *, session_id: str, key: str, ask: Ask, save_turn: SaveTurn) -> None:
        """Run the call's server side until it ends: answer handoffs with ``ask``, record turns."""


@dataclass
class LiveTurns:
    """Builds turns from GPT-Live's transcript events.

    A turn is the caller's words plus the agent's reply. It ends when the caller
    speaks again after the agent has spoken, or when the call ends. A turn handed
    to the flow is saved by the flow run, so only the others are returned for saving.
    """

    user: str = ""
    agent: str = ""
    agent_spoke: bool = False
    delegated: bool = False
    finished: list[tuple[str, str]] = field(default_factory=list)

    def caller_said(self, text: str) -> None:
        if self.agent_spoke:
            self.close()
        self.user += text

    def agent_said(self, text: str) -> None:
        self.agent_spoke = True
        self.agent += text

    def take_question(self) -> str:
        """The caller's words since the last handoff; the flow gets this turn only."""
        self.delegated = True
        question, self.user = self.user.strip(), ""
        return question

    def close(self) -> None:
        user, agent = self.user.strip(), self.agent.strip()
        if not self.delegated and (user or agent):
            self.finished.append((user, agent))
        self.user, self.agent, self.agent_spoke, self.delegated = "", "", False, False

    def pop_finished(self) -> list[tuple[str, str]]:
        finished, self.finished = self.finished, []
        return finished


class GptLiveProvider:
    """OpenAI GPT-Live: WebRTC audio from the browser, a sideband WebSocket for the server."""

    async def start(self, *, sdp: str, model: str, instructions: str, key: str) -> VoiceCallStart:
        payload = {
            # client delegation: GPT-Live hands questions to whoever controls the call.
            "session": {"model": model, "instructions": instructions, "delegation": {"type": "client"}},
            "transport": {"type": "webrtc", "sdp": sdp},
        }
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    GPT_LIVE_SESSIONS_URL, json=payload, headers={"Authorization": f"Bearer {key}"}
                )
        except httpx.HTTPError as exc:
            await logger.aerror(f"GPT-Live session request failed: {exc!r}")
            raise VoiceProviderError(502, "Could not reach GPT-Live") from exc

        if response.status_code >= 400:  # noqa: PLR2004
            # OpenAI's error says why (bad key, no access to the model); it holds no secret.
            try:
                message = response.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = response.text[:500]
            await logger.awarning(f"GPT-Live rejected session ({response.status_code}): {message}")
            raise VoiceProviderError(
                502, {"code": "gpt_live_rejected", "status": response.status_code, "message": message}
            )
        answer = response.json()
        return VoiceCallStart(session_id=str((answer.get("session") or {}).get("id") or ""), answer=answer)

    async def control(self, *, session_id: str, key: str, ask: Ask, save_turn: SaveTurn) -> None:
        url = GPT_LIVE_ATTACH_URL.format(session_id=session_id)
        turns = LiveTurns()
        seen: set[str] = set()
        # A flow run takes seconds; answering in a task keeps reading the caller's words meanwhile.
        answering: set[asyncio.Task] = set()
        async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {key}"}) as socket:
            await logger.ainfo(f"GPT-Live sideband attached to {session_id}")
            try:
                async for raw in socket:
                    event = json.loads(raw)
                    # Attaching replays recent events; each is handled once.
                    event_id = event.get("event_id")
                    if event_id in seen:
                        continue
                    if event_id:
                        seen.add(event_id)
                    kind = event.get("type")
                    if kind == "session.input_transcript.delta":
                        turns.caller_said(event.get("delta") or "")
                    elif kind == "session.output_transcript.delta":
                        turns.agent_said(event.get("delta") or "")
                    elif kind == "session.delegation.created":
                        delegation_id = (event.get("delegation") or {}).get("id")
                        if delegation_id:
                            task = asyncio.create_task(self._answer(socket, delegation_id, turns.take_question(), ask))
                            answering.add(task)
                            task.add_done_callback(answering.discard)
                    elif kind == "session.closed":
                        break
                    for user, agent in turns.pop_finished():
                        await save_turn(user, agent)
            finally:
                # Let in-flight answers reach the caller before the socket closes.
                await asyncio.gather(*answering, return_exceptions=True)
                turns.close()
                for user, agent in turns.pop_finished():
                    await save_turn(user, agent)
                await logger.ainfo(f"GPT-Live sideband for {session_id} ended")

    @staticmethod
    async def _answer(socket: Any, delegation_id: str, question: str, ask: Ask) -> None:
        reply = NO_QUESTION_REPLY
        if question:
            try:
                reply = await ask(question) or "The flow returned no answer."
            except Exception as exc:  # noqa: BLE001
                # The caller is waiting on the line; say so instead of going silent.
                await logger.aerror(f"Voice handoff failed: {exc!r}")
                reply = "The flow failed to answer."
        await socket.send(
            json.dumps(
                {
                    "type": "session.commentary.append",
                    "event_id": f"answer_{delegation_id}",
                    "delegation_id": delegation_id,
                    "content": reply,
                }
            )
        )


PROVIDERS: dict[str, VoiceProvider] = {GPT_LIVE_PROVIDER: GptLiveProvider()}

# Server-side call controllers outlive the request that started them; keep references
# so they are not garbage-collected mid-call.
_running_calls: set[asyncio.Task] = set()


def run_in_background(coro: Awaitable[None], name: str) -> None:
    task = asyncio.create_task(coro, name=name)
    _running_calls.add(task)
    task.add_done_callback(_running_calls.discard)
