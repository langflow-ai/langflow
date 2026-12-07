"""What the HarnessLoopRuntime test modules share: a scripted model, a fully wired Agent, and both ways to run it.

`build` gives an Agent with every harness control bound, `run_packaged` runs it through `create_agent` and
`make_runtime` plus `drive` through the runtime. The `flows` fixture (conftest.py) scripts the reviewed flows.
"""

import asyncio
import json
from copy import deepcopy
from dataclasses import dataclass, field
from types import SimpleNamespace
from uuid import UUID, uuid4

import lfx.custom  # noqa: F401  (breaks an import cycle, like the test runner does)
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from lfx.base.agents.hooks import HookBinding
from lfx.base.agents.loop_runtime import HarnessLoopRuntime
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.projects.artifacts import SOURCE_EVIDENCE_KIND
from lfx.projects.compaction import CompactionBinding
from lfx.projects.context import ContextBinding
from lfx.projects.permissions import PermissionBinding
from lfx.projects.skills import HarnessSkills, skill_pack_manifest
from pydantic import Field

PROJECT_ID = UUID(int=1)
FLOW_ID = str(UUID(int=2))


class ScriptedModel(BaseChatModel):
    """Emits scripted tool calls by call index. Records what each call saw and what was bound."""

    script: list = Field(default_factory=list)
    seen: list = Field(default_factory=list)
    bound: list = Field(default_factory=list)
    delay: float = 0

    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        self.bound.append(([t.name for t in tools], kwargs))
        return self

    def bind(self, **kwargs):
        self.bound.append(([], kwargs))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
        index = len(self.seen)
        self.seen.append(deepcopy(messages))
        calls = self.script[index] if index < len(self.script) else []
        message = AIMessage(content="" if calls else "done", tool_calls=calls)
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        await asyncio.sleep(self.delay)
        return self._generate(messages, stop, run_manager, **kwargs)


class EventSink(AsyncCallbackHandler):
    def __init__(self):
        self.events = []

    async def on_custom_event(self, name, data, **kwargs):  # noqa: ARG002
        if name == "harness_runtime":
            self.events.append(data)


def scripted_call(name, args, cid):
    return {"name": name, "args": args, "id": cid, "type": "tool_call"}


def _binding(cls, **extra):
    return cls(flow_id=FLOW_ID, node_id="n", output_name="o", revision="r" * 8, **extra)


def human_turn():
    return [HumanMessage(content="Find animal facts and clean up.", id="h1")]


@dataclass
class Flows:
    """What the scripted reviewed flows decide, and what they were asked."""

    permission_action: str = "approve"
    calls: list = field(default_factory=list)


def build(script_prefix=(), *, retry=True, harness=True, **settings):
    """A fresh Agent with every harness control wired, plus its scripted model and tool side effects."""
    effects: list = []

    @tool(response_format="content_and_artifact")
    def search(query: str):
        """Search the web."""
        effects.append(("search", query))
        source = {"uri": f"https://example.org/{query}", "title": query, "content": f"captured {query}"}
        return f"results for {query}: " + "lorem ipsum " * 150, {"kind": SOURCE_EVIDENCE_KIND, "source": source}

    @tool
    def delete_file(path: str) -> str:
        """Delete a file."""
        effects.append(("delete_file", path))
        return f"deleted {path}"

    manifest = skill_pack_manifest(
        PROJECT_ID,
        "Research",
        {"skills": [{"name": "verify-sources", "description": "Verify sources", "instructions": "SKILL BODY: cite."}]},
    )
    skill_key = f"{PROJECT_ID}:verify-sources"
    model = ScriptedModel(
        script=[
            *script_prefix,
            [
                scripted_call("search", {"query": "cats"}, "c1"),
                scripted_call("delete_file", {"path": "/etc/hosts"}, "c2"),
            ],
            [scripted_call("activate_skill", {"skill": skill_key}, "c3")],
            [scripted_call("search", {"query": "dogs"}, "c4")],
            [scripted_call("search", {"query": "birds"}, "c5")],
            [],  # would answer "done"; the call limit (4) ends the run first
        ]
    )
    component = AgentComponent(_user_id="u")
    component.set(
        model=model,
        tools=[search, delete_file],
        system_prompt="You are a test agent.",
        max_iterations=4,
        handle_parsing_errors=retry,
    )
    if harness:
        hook = lambda event, **extra: _binding(HookBinding, on_event=event, **extra).model_dump()  # noqa: E731
        component.set(
            hook_bindings=json.dumps(
                [
                    hook("before_tool_call", mode="control", on_failure="stop"),
                    hook("before_llm_call", mode="control", on_failure="stop"),
                    hook("after_llm_call"),
                ]
            ),
            permission_binding=_binding(PermissionBinding).model_dump_json(),
            context_binding=_binding(ContextBinding).model_dump_json(),
            compaction_binding=_binding(CompactionBinding, trigger_tokens=300).model_dump_json(),
            skill_bindings=HarnessSkills(packs=(manifest,)).model_dump_json(),
        )
    component.set(**settings)
    component._vertex = SimpleNamespace(
        graph=SimpleNamespace(context={}, run_id=str(uuid4()), session_id=str(uuid4()), human_input_decisions={})
    )
    return component, model, [search, delete_file], effects


async def run_packaged(component, model):
    """The packaged path: the runnable and the config the Agent component itself builds."""
    sink = EventSink()
    agent = component.create_agent_runnable()
    model.bound.clear()  # create_agent_runnable validates tool binding once, eagerly
    config = {
        "configurable": {"thread_id": component._agent_thread_id()},
        "callbacks": [sink],
        "recursion_limit": component._compute_recursion_limit(),
    }
    state = await agent.ainvoke({"messages": human_turn()}, config)
    return state["messages"], state, sink


def make_runtime(component, model, sink=None):
    return HarnessLoopRuntime(
        model=model,
        tools=component.tools,
        system_prompt=component.system_prompt,
        middleware=component._build_middleware(model),
        callbacks=[sink] if sink else None,
    )


async def drive(runtime, messages):
    """The reference Agent Block loop: model, tools in parallel, stop on the runtime's signal, finish."""
    for _ in range(20):
        messages = await runtime.model_call(messages)
        if runtime.stopped or not getattr(messages[-1], "tool_calls", None):
            break
        messages = [*messages, *await runtime.tool_calls(messages)]
        if runtime.stopped:
            break
    await runtime.finish()
    return messages


@tool
def echo(text: str) -> str:
    """Echo."""
    return text


@tool(return_direct=True)
def answer(text: str) -> str:
    """Answer and end the run."""
    return text


def one_echo():
    return [[scripted_call("echo", {"text": "x"}, "e1")]]


async def both_paths(make_middleware, *, tools=(echo,), script=None, model_kwargs=None):
    """Run the same middleware through create_agent, then the runtime. Returns (model, log, messages) for each."""
    outcomes = []
    for packaged in (True, False):
        log: list = []
        model = ScriptedModel(script=script if script is not None else one_echo(), **(model_kwargs or {}))
        middleware = make_middleware(log)
        if packaged:
            agent = create_agent(model=model, tools=list(tools), system_prompt="s", middleware=middleware)
            messages = (await agent.ainvoke({"messages": [HumanMessage("hi")]}))["messages"]
        else:
            runtime = HarnessLoopRuntime(model=model, tools=list(tools), system_prompt="s", middleware=middleware)
            messages = await drive(runtime, [HumanMessage("hi")])
        outcomes.append((model, log, messages))
    return outcomes


class SeesAtFinish(AgentMiddleware):
    """Records the history the end-of-run hooks get."""

    def __init__(self):
        super().__init__()
        self.seen = []

    async def aafter_agent(self, state, runtime):  # noqa: ARG002
        self.seen.append([m.content for m in state["messages"]])


def blocked_send_agent():
    """An Agent whose only tool asks for approval on its own, under "Block all tools"."""
    ran = []

    @tool
    def send(to: str) -> str:
        """Send mail."""
        ran.append(to)
        return f"sent to {to}"

    send.metadata = {"approval_actions": ["approve", "reject"]}
    model = ScriptedModel(script=[[scripted_call("send", {"to": "ceo"}, "s1")]])
    component = AgentComponent(_user_id="u")
    component.set(model=model, tools=[send], system_prompt="s", max_iterations=5, tool_policy="deny")
    component._vertex = SimpleNamespace(
        graph=SimpleNamespace(context={}, run_id=str(uuid4()), session_id=str(uuid4()), human_input_decisions={})
    )
    return component, model, ran
