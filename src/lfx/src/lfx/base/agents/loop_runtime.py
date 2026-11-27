"""Run the harness middleware around a model/tool loop that is not `create_agent`.

Agent Blocks call the model and tools themselves, so they would skip every control the
packaged Agent applies as LangChain middleware. `HarnessLoopRuntime` takes the list that
`AgentComponent._build_middleware` returns and applies the same hooks, in the same order:

- `model_call`: before_model, wrap_model_call chain, the model, after_model
- `tool_calls`: the calls of the AI message that ends the history, in parallel, through LangGraph's public
  `ToolNode` with the wrap_tool_call chain
- `finish`: after_agent

It matches `create_agent` or raises. Overrides it cannot run (`before_agent`), a `jump_to`
other than "end", a wrap_model_call Command with goto/resume/graph, and a requested
`response_format` raise `NotImplementedError`.

The message history belongs to the caller. The runtime records the history it saw last, so
`finish()` runs the end-of-run hooks on it: what the last `model_call` returned, or the last tool
batch's history and the messages its calls returned, in call order. The runtime also keeps the harness bookkeeping
(call counts, active skill, source evidence) in one private state dict, readable through `state`.
Every writer (model_call, tool Commands, finish) collects the keys it changed and commits only
those, under the lock, so a write never replaces a key it did not touch.

Each call runs inside a LangGraph `entrypoint`: Permission flows use `@task` and harness events use
`adispatch_custom_event`, and both need a parent run. Each call of a tool batch is a `task`. Every
call also runs in the context the runtime was built in, so its tools and middleware see the builder's
flow, message and file scopes, wherever the caller runs.

Tool approval: a runtime built with `savers` can pause a tool batch the caller names with a
`BatchPause`. The batch then runs under that batch's saver, a call that asks for a decision raises
`ToolCallsPaused`, and calling again with the same name continues the batch. A finished call never
runs again, because a task returns its messages and its state changes and the batch commits them.
The batch's saved input keeps the history and the bookkeeping it started with, so a runtime rebuilt
after the pause gets both back.

Concurrency: `model_call` and `finish` are serialized by a lock, because they read and replace
the state. The calls of a batch run in parallel, as in the packaged loop, and a batch may overlap a
`model_call`: each call reads the state as it was when the batch started, and the batch's state
updates are committed under the lock. Two calls that update the same key keep the later one in the
batch. `stopped` is the single end-of-run signal, and `tool_calls` runs nothing once it is set. The messages of a
batch that ended the run (every tool was `return_direct`) carry `RETURN_DIRECT` in their response metadata, for a
caller that reads them after the runtime is gone.

In a batch that cannot pause, a call that needs an approval decision fails with `NestedHITLUnsupportedError` and
`LOOP_APPROVAL_UNSUPPORTED`: before any call of its batch runs when a tool-approval middleware always asks for that
tool, or at the call when the middleware decides per call (a Permission flow).
"""

import asyncio
import contextvars
import inspect
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from langchain.agents.middleware import (
    AgentMiddleware,
    ExtendedModelResponse,
    HumanInTheLoopMiddleware,
    ModelRequest,
    ModelResponse,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.func import entrypoint, task
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.tool_node import ToolCallRequest, ToolCallWithContext
from langgraph.runtime import Runtime
from langgraph.types import Command, Interrupt

from lfx.base.agents.permissions import DecidesApprovalPerCall
from lfx.run.hitl import NestedHITLUnsupportedError

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

_INTERRUPT = "__interrupt__"
LOOP_APPROVAL_UNSUPPORTED = (
    "A tool call needs an approval decision, and only an Execute Tool that feeds back the While Loop of an Agent's "
    "loop flow, in a run that can pause, can ask for it. Otherwise run tools that need approval through the Agent's "
    "packaged loop."
)
# The response metadata flag on the messages of a tool batch that ended the run (every tool was `return_direct`).
RETURN_DIRECT = "return_direct"

Hook = Callable[[dict, Runtime], Any]
# The saver of each tool batch that can pause, by the batch's name.
BatchSavers = Callable[[str], BaseCheckpointSaver]


@dataclass(frozen=True)
class BatchPause:
    """What lets a tool batch wait for a decision: its name, which picks its saver, and the answer to each interrupt.

    `answer` returns the resume value for an interrupt of the paused batch, or None to ask again.
    """

    name: str
    answer: Callable[[Interrupt], dict | None]


class ToolCallsPaused(Exception):  # noqa: N818
    """A call of the batch waits for a decision. `interrupt` is the one to ask for."""

    def __init__(self, interrupt: Interrupt) -> None:
        self.interrupt = interrupt
        super().__init__("A tool call is waiting for a decision.")


def _overrides(middleware: AgentMiddleware, *names: str) -> bool:
    return any(getattr(type(middleware), name) is not getattr(AgentMiddleware, name) for name in names)


def _hooks(middleware: list[AgentMiddleware], sync_name: str, async_name: str) -> list[Hook]:
    """The hook create_agent runs for each middleware: the async override if any, else the sync one."""
    return [
        getattr(m, async_name) if _overrides(m, async_name) else getattr(m, sync_name)
        for m in middleware
        if _overrides(m, sync_name, async_name)
    ]


def pending_tool_calls(messages: list[BaseMessage]) -> list[ToolCall]:
    """The tool calls the model asked for, when the history ends in its AI message."""
    return messages[-1].tool_calls if messages and isinstance(messages[-1], AIMessage) else []


def _no_interrupt(result: Any) -> None:
    # Without a checkpointer an entrypoint returns the interrupt instead of raising it.
    if isinstance(result, dict) and _INTERRUPT in result:
        raise NestedHITLUnsupportedError(LOOP_APPROVAL_UNSUPPORTED)


def _apply(state: dict, changes: dict, update: dict | None) -> str | None:
    """Merge a middleware update into `state`, record the keys it set in `changes`, return its `jump_to`."""
    for key, value in (update or {}).items():
        if key == "messages":
            state["messages"] = add_messages(state["messages"], value)
        elif key != "jump_to":
            state[key] = changes[key] = value
    return (update or {}).get("jump_to")


def _tool_packet(call: ToolCall, state: dict) -> ToolCallWithContext:
    # The legacy Send payload ToolNode still accepts. create_agent dispatches it through graph
    # channels; the runtime has none, so it hands the same packet to ToolNode directly.
    return ToolCallWithContext(__type="tool_call_with_context", tool_call=call, state=state)


class HarnessLoopRuntime:
    def __init__(
        self,
        *,
        model: BaseChatModel | None,
        tools: list[BaseTool],
        system_prompt: str | None,
        middleware: list[AgentMiddleware],
        callbacks: list | None = None,
        savers: BatchSavers | None = None,
    ) -> None:
        """`model` is None for a runtime that only runs tools. A `system_prompt` of None sends no system message.

        `savers` lets a tool batch the caller names pause for a decision.
        """
        for m in middleware:
            if _overrides(m, "before_agent", "abefore_agent"):
                msg = f"{m.name} overrides before_agent, which HarnessLoopRuntime does not run."
                raise NotImplementedError(msg)
        self._model = model
        self._system_prompt = system_prompt
        self._config: RunnableConfig = {"callbacks": callbacks or []}
        self._before = _hooks(middleware, "before_model", "abefore_model")
        # create_agent runs "after" hooks in reverse order.
        self._after = _hooks(middleware, "after_model", "aafter_model")[::-1]
        self._after_agent = _hooks(middleware, "after_agent", "aafter_agent")[::-1]
        self._wrap_model = [m for m in middleware if _overrides(m, "wrap_model_call", "awrap_model_call")]
        self._wrap_tool = [m for m in middleware if _overrides(m, "wrap_tool_call", "awrap_tool_call")]
        # The registry and its order belong to ToolNode: middleware tools first, as in create_agent.
        middleware_tools = [t for m in middleware for t in getattr(m, "tools", [])]
        self._tool_node = ToolNode([*middleware_tools, *tools], awrap_tool_call=self._tool_chain)
        self._state: dict[str, Any] = {}
        self._stopped = False
        self._history: list[BaseMessage] = []
        self._lock = asyncio.Lock()
        self._savers = savers
        self._context = contextvars.copy_context()
        self._model_entry = entrypoint()(self._run_model_call)
        self._tool_batch = entrypoint()(self._run_tool_batch)
        self._tool_task = task(name="harness_tool_call")(self._run_tool_call)
        self._finish_entry = entrypoint()(self._run_finish)

    @property
    def stopped(self) -> bool:
        """True once the run is over: a middleware ended it (`jump_to` end) or the last turn was all `return_direct`."""
        return self._stopped

    @property
    def state(self) -> dict[str, Any]:
        """A copy of the harness bookkeeping (call counts, active skill, source evidence)."""
        return dict(self._state)

    async def model_call(self, messages: list[BaseMessage]) -> list[BaseMessage]:
        """Return the rewritten history. The new AIMessage is last, unless the run was stopped."""
        async with self._lock:
            result = await self._in_context(self._model_entry.ainvoke(list(messages), self._config))
            _no_interrupt(result)
            self._history = list(result)
        return result

    async def tool_calls(self, messages: list[BaseMessage], *, pause: BatchPause | None = None) -> list[BaseMessage]:
        """Run the tool calls of the AI message that ends `messages`, in parallel, and return their messages.

        Each call adds its ToolMessage, or the messages of the Command it returned, in call order, as create_agent
        adds them to the history. Nothing runs once the run has stopped, or when `messages` does not end in an AI
        message with tool calls.

        The batch can wait for a decision when the runtime has `savers` and the caller names the batch with `pause`.
        Then a call that asks raises ToolCallsPaused, and calling again with the same name continues the batch, with
        `pause.answer` answering each interrupt. A continued batch runs from its own saved input, its calls, history
        and bookkeeping, and a call that finished before the pause does not run again.
        """
        calls = pending_tool_calls(messages)
        if self._stopped or not calls:
            return []
        saver = self._savers(pause.name) if self._savers and pause else None
        if saver is None and any(self._needs_decision(call["name"]) for call in calls):
            raise NestedHITLUnsupportedError(LOOP_APPROVAL_UNSUPPORTED)
        config: RunnableConfig = self._config
        entry, resumed = self._tool_batch, False
        # Message ids as create_agent has them, so middleware evidence (retained_message_ids) agrees.
        payload: Any = {"calls": list(calls), "messages": add_messages([], list(messages)), "state": dict(self._state)}
        if saver is not None and pause is not None:
            entry = entrypoint(checkpointer=saver)(self._run_tool_batch)
            config = {**self._config, "configurable": {"thread_id": pause.name}}
            snapshot = await entry.aget_state(config)
            resumed = snapshot.created_at is not None
            if resumed:
                # The snapshot lists every interrupt the batch raised, answered ones too, and LangGraph ignores an
                # answer to one that was answered before.
                answers = {interrupt.id: pause.answer(interrupt) for interrupt in snapshot.interrupts}
                payload = Command(resume={key: value for key, value in answers.items() if value is not None})
        result = await self._in_context(entry.ainvoke(payload, config))
        if saver is not None and isinstance(result, dict) and _INTERRUPT in result:
            raise ToolCallsPaused(result[_INTERRUPT][0])
        _no_interrupt(result)
        returned = [message for call_messages, _ in result["results"] for message in call_messages]
        async with self._lock:
            if resumed:  # a runtime rebuilt after the pause gets the bookkeeping the batch started with
                self._state.update(result["state"])
            for _, changes in result["results"]:
                self._state.update(changes)
            self._history = [*result["messages"], *returned]
        self._note_return_direct(result["calls"], returned)
        return returned

    async def finish(self) -> None:
        """Run the end-of-run hooks on the history the runtime saw last, folding the final tool results into the state.

        That history is what the last `model_call` returned, or the last tool batch's history and its results.
        """
        async with self._lock:
            result = await self._in_context(self._finish_entry.ainvoke(list(self._history), self._config))
        _no_interrupt(result)

    def _in_context(self, call: Coroutine) -> asyncio.Task:
        # A task copies the context it is created in. Creating it inside the builder's context, rather than with
        # create_task's `context` argument, which Python 3.10 lacks, runs the call under the builder's scopes.
        return self._context.run(asyncio.create_task, call)

    def _needs_decision(self, name: str) -> bool:
        """Whether every call to tool `name` asks for an approval decision, which a batch that cannot pause refuses.

        A tool-approval middleware (HumanInTheLoopMiddleware) asks for the tools its `interrupt_on` names, as the
        packaged loop does: the "ask" policy, or a tool's own `approval_actions` under its defaults. One that decides
        per call (a Permission flow) also names every tool, but whether it asks is known only at the call.
        """
        return any(
            isinstance(m, HumanInTheLoopMiddleware)
            and not isinstance(m, DecidesApprovalPerCall)
            and name in m.interrupt_on
            for m in self._wrap_tool
        )

    async def _run_hooks(self, hooks: list[Hook], state: dict, changes: dict, runtime: Runtime) -> bool:
        """Run one phase like create_agent: `jump_to` end stops the phase, other targets are unsupported."""
        for hook in hooks:
            if inspect.iscoroutinefunction(hook):
                update = await hook(state, runtime)
            else:  # create_agent runs a sync-only hook in an executor
                update = await asyncio.to_thread(hook, state, runtime)
            jump = _apply(state, changes, update)
            if jump == "end":
                return True
            if jump:
                msg = f"jump_to {jump!r} is not supported by HarnessLoopRuntime. Only 'end' is."
                raise NotImplementedError(msg)
        return False

    async def _run_model_call(self, messages: list[BaseMessage], *, runtime: Runtime) -> list[BaseMessage]:
        # Message ids as create_agent has them, so middleware evidence (retained_message_ids) agrees.
        state: dict[str, Any] = dict(self._state, messages=add_messages([], list(messages)))
        changes = {}
        if await self._run_hooks(self._before, state, changes, runtime):
            self._stopped = True
        else:
            request = ModelRequest(
                model=self._model,  # ty: ignore[invalid-argument-type]  # only a runtime built with a model calls it
                tools=list(self._tool_node.tools_by_name.values()),
                # create_agent sends a system message for any prompt that is not None, an empty one included.
                system_message=SystemMessage(self._system_prompt) if self._system_prompt is not None else None,
                messages=state["messages"],
                tool_choice=None,
                state=state,  # ty: ignore[invalid-argument-type]  # AgentState plus the middleware keys, as create_agent passes
                runtime=runtime,
            )
            response, commands = await self._chain_model(request)
            for command in commands:
                self._check_command(command)
            _apply(state, changes, {"messages": response.result})
            for command in commands:
                jump = _apply(state, changes, command.update)
                if jump == "end":
                    self._stopped = True
                elif jump:
                    msg = f"jump_to {jump!r} is not supported by HarnessLoopRuntime. Only 'end' is."
                    raise NotImplementedError(msg)
            if await self._run_hooks(self._after, state, changes, runtime):
                self._stopped = True
        self._state.update(changes)
        return state["messages"]

    @staticmethod
    def _check_command(command: Command) -> None:
        for field, label in ((command.goto, "goto"), (command.resume, "resume"), (command.graph, "graph")):
            if field:
                msg = f"Command {label} is not supported in wrap_model_call middleware."
                raise NotImplementedError(msg)

    async def _chain_model(self, request: ModelRequest) -> tuple[ModelResponse, list[Command]]:
        """Run the wrap_model_call chain. Commands come inner-first, from the last handler call of each layer."""

        async def run(i: int, req: ModelRequest) -> tuple[ModelResponse, list[Command]]:
            if i == len(self._wrap_model):
                return await self._execute_model(req), []
            inner: list[Command] = []

            async def handler(r: ModelRequest) -> ModelResponse:
                nonlocal inner
                response, inner = await run(i + 1, r)  # a retried handler call replaces the earlier commands
                return response

            out = await self._wrap_model[i].awrap_model_call(req, handler)
            own = list(inner)
            if isinstance(out, ExtendedModelResponse):
                if out.command:
                    own.append(out.command)
                out = out.model_response
            return (ModelResponse(result=[out]) if isinstance(out, AIMessage) else out), own

        return await run(0, request)

    async def _execute_model(self, request: ModelRequest) -> ModelResponse:
        if request.response_format is not None:
            msg = "HarnessLoopRuntime does not support response_format."
            raise NotImplementedError(msg)
        if request.model is None:
            msg = "This HarnessLoopRuntime was built without a model, so it cannot make a model call."
            raise ValueError(msg)
        settings = request.model_settings
        model = (
            request.model.bind_tools(request.tools, tool_choice=request.tool_choice, **settings)
            if request.tools
            else request.model.bind(**settings)
        )
        prefix = [request.system_message] if request.system_message else []
        return ModelResponse(result=[await model.ainvoke([*prefix, *request.messages])])

    async def _tool_chain(
        self,
        request: ToolCallRequest,
        execute: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        async def run(i: int, req: ToolCallRequest) -> ToolMessage | Command:
            if i == len(self._wrap_tool):
                return await execute(req)
            return await self._wrap_tool[i].awrap_tool_call(req, lambda r: run(i + 1, r))

        return await run(0, request)

    async def _run_tool_batch(self, payload: dict) -> dict:
        futures = [self._tool_task(call, payload["messages"], payload["state"]) for call in payload["calls"]]
        # gather, so a second call's interrupt is collected with the first one's instead of logged as unretrieved.
        return {**payload, "results": list(await asyncio.gather(*futures))}

    async def _run_tool_call(
        self, call: ToolCall, messages: list[BaseMessage], batch_state: dict
    ) -> tuple[list[BaseMessage], dict]:
        """One call of a batch: the messages it adds and the state keys it changed, which the batch commits."""
        state = {**batch_state, "messages": messages}
        result = await self._tool_node.ainvoke(_tool_packet(call, state))
        out = result["messages"][-1] if isinstance(result, dict) else result[-1]  # dict, or [Command]
        if not isinstance(out, Command):
            return [out], {}
        # Skills: a state update plus messages. create_agent adds them all, in order.
        changes: dict = {}
        _apply(state, changes, out.update)
        added = list((out.update or {}).get("messages") or [])
        if not any(isinstance(m, ToolMessage) and m.tool_call_id == call["id"] for m in added):
            msg = f"Tool {call['name']!r} returned a Command without a ToolMessage for call {call['id']!r}."
            raise ValueError(msg)
        return added, changes

    def _note_return_direct(self, calls: list[ToolCall], returned: list[BaseMessage]) -> None:
        """create_agent ends the run once every tool the turn called is `return_direct`.

        The batch's messages then carry RETURN_DIRECT.
        """
        tools = self._tool_node.tools_by_name
        turn = [c for c in calls if c["name"] in tools]  # create_agent counts only calls it has a tool for
        if turn and all(tools[c["name"]].return_direct for c in turn):
            self._stopped = True
            for message in returned:
                message.response_metadata[RETURN_DIRECT] = True

    async def _run_finish(self, messages: list[BaseMessage], *, runtime: Runtime) -> None:
        state, changes = {**self._state, "messages": add_messages([], list(messages))}, {}
        await self._run_hooks(self._after_agent, state, changes, runtime)
        self._state.update(changes)
