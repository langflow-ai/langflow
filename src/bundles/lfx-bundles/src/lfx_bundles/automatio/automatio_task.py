"""Hand a web task to an Automatio agent and return its written answer."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MultilineInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.automatio.automatio_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    AutomatioAPIError,
    automatio_request,
)

DEFAULT_MAX_WAIT_SECONDS = 600.0
POLL_SECONDS = 5.0
MAX_TRIES = 4
# The shortest time one look at the task gets, so a look at the very end of the wait can still answer.
MIN_LOOK_SECONDS = 1.0
# The states in which a task no longer changes by itself.
ENDED_STATUSES = frozenset({"completed", "failed", "cancelled", "awaiting_input"})


class AutomatioTaskComponent(Component):
    """Start a task, wait for it and return what the agent wrote.

    The agent does its searching and reading in its own context, so only the finished answer
    enters the flow.
    """

    display_name = "Automatio Task"
    description = (
        "Give a web research task to a separate agent in plain words and get its written answer. "
        "Suited to work that takes many searches and pages. It can take several minutes."
    )
    documentation = DOCUMENTATION_URL
    icon = "Automatio"
    name = "AutomatioTask"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Automatio API Key",
            info=f"{API_KEY_INFO} The key needs agent runs switched on.",
            required=True,
        ),
        MultilineInput(
            name="goal",
            display_name="Goal",
            info="What should be done, with every fact the agent needs. It does not see this flow or conversation.",
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="max_wait_seconds",
            display_name="Max Wait (seconds)",
            info="How long to wait for the task. A task that takes longer keeps running, and its ID is returned.",
            value=DEFAULT_MAX_WAIT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Answer", name="answer", method="run_task"),
    ]

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, deadline: float | None = None
    ) -> dict[str, Any]:
        """Send one request, repeating it when the failure can pass by itself.

        A repeated start is safe: it carries the same idempotency key, so it returns the first task.
        With a ``deadline``, neither the request nor the pause before a repeat goes past it.
        """
        attempt = 1
        while True:
            timeout = DEFAULT_TIMEOUT_SECONDS
            if deadline is not None:
                timeout = min(timeout, max(MIN_LOOK_SECONDS, deadline - time.monotonic()))
            try:
                request = automatio_request(method, path, api_key=self.api_key, timeout=timeout, payload=payload)
                # The client's own timeout counts each phase of a request; this one counts all of it.
                return await asyncio.wait_for(request, timeout)
            except asyncio.TimeoutError:
                failure = AutomatioAPIError(f"Automatio did not answer within {timeout:g} seconds.", retryable=True)
            except AutomatioAPIError as exc:
                failure = exc
            pause = POLL_SECONDS * attempt
            if (
                not failure.retryable
                or attempt >= MAX_TRIES
                or (deadline is not None and time.monotonic() + pause > deadline)
            ):
                raise failure
            await asyncio.sleep(pause)
            attempt += 1

    async def _finished_task(self, goal: str) -> dict[str, Any]:
        """Start the task and look at it until it ends or the time to wait is over."""
        wait = float(self.max_wait_seconds or DEFAULT_MAX_WAIT_SECONDS)
        deadline = time.monotonic() + wait
        started = await self._request("POST", "agent", {"goal": goal, "idempotencyKey": f"langflow-{uuid4()}"})
        task_id = str(started.get("jobId") or "")
        if not task_id:
            msg = "Automatio returned an answer without a task ID."
            raise AutomatioAPIError(msg)
        while True:
            try:
                task = await self._request("GET", f"agent/{quote(task_id, safe='')}", deadline=deadline)
            except AutomatioAPIError as exc:
                if exc.retryable and time.monotonic() + POLL_SECONDS > deadline:
                    # The wait is over and only the last look failed: the task itself goes on.
                    return {"jobId": task_id}
                # The task was started, so its ID goes into the answer beside the error.
                exc.task_id = task_id
                raise
            if task.get("status") in ENDED_STATUSES or time.monotonic() + POLL_SECONDS > deadline:
                return {**task, "jobId": task_id}
            await asyncio.sleep(POLL_SECONDS)

    async def run_task(self) -> Data:
        """Return the task as one ``Data``; the agent's answer is the ``text``."""
        try:
            goal = str(self.goal or "").strip()
            if not goal:
                msg = "Enter a goal: what the agent should do."
                raise AutomatioAPIError(msg)
            task = await self._finished_task(goal)
        except AutomatioAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            failed = {"error": str(exc), "text": str(exc)}
            if exc.task_id:
                failed["task_id"] = exc.task_id
            return Data(data=failed)

        status = str(task.get("status") or "")
        answer = str(task.get("result") or "")
        data = {"task_id": task["jobId"], "status": status, "credits_spent": task.get("creditsSpent"), "text": answer}
        if status == "awaiting_input":
            data["text"] = f"The agent stopped to ask a question. Run it again with the answer in the goal. {answer}"
        elif status in ENDED_STATUSES - {"completed"}:
            data["error"] = data["text"] = f"The task ended as {status}. {answer}".strip()
        elif status != "completed":
            data["text"] = f"The task is still running. Its ID is {task['jobId']}."
        result = Data(data=data)
        self.status = result
        return result
