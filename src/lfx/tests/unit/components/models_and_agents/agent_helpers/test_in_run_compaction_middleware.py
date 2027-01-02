"""In-run compaction: it bounds one run, fails open, stays out of the chat stream and keeps tool approval working."""

from __future__ import annotations

import re
from unittest.mock import patch

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from lfx.base.agents.events import process_agent_events
from lfx.components.models_and_agents.agent_helpers.graph_event_adapter import adapt_graph_events_to_executor_shape
from lfx.components.models_and_agents.agent_helpers.in_run_compaction_middleware import (
    COMPACTION_PROMPT,
    InRunCompactionMiddleware,
)
from lfx.schema.message import Message

WINDOW = 2_000  # compact at 1,600 tokens, keep 500
SUMMARY = "SUMMARY-OF-EARLIER-TOOL-CALLS"


class ToolCapableFakeChat(FakeMessagesListChatModel):
    def bind_tools(self, _tools, **_kwargs):  # type: ignore[override]
        return self


class BrokenChat(FakeMessagesListChatModel):
    async def _agenerate(self, *_args, **_kwargs):
        msg = "provider down"
        raise RuntimeError(msg)


@tool
def read_page(page: int) -> str:
    """Return one page of a long document."""
    return f"page {page} " + "x" * 2_400


@tool
def publish(text: str) -> str:
    """Publish the text. Needs approval."""
    return f"published {text}"


def _call(name: str, args: dict, call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"id": call_id, "name": name, "args": args, "type": "tool_call"}])


def _main_model(final: list[AIMessage]) -> ToolCapableFakeChat:
    pages = [_call("read_page", {"page": i}, f"call_{i}") for i in range(4)]
    return ToolCapableFakeChat(responses=[*pages, *final])


def _compacted(messages) -> bool:
    return any(
        isinstance(m, HumanMessage) and m.additional_kwargs.get("lc_source") == "summarization" for m in messages
    )


async def test_should_compact_a_long_run_and_keep_the_summary_out_of_the_chat_stream():
    summarizer = FakeMessagesListChatModel(responses=[AIMessage(content=SUMMARY)])
    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )
    raw_events = []

    async def record(stream):
        async for event in stream:
            raw_events.append(event)
            yield event

    adapted = [
        e
        async for e in adapt_graph_events_to_executor_shape(
            record(agent.astream_events({"messages": [("user", "read the pages")]}, version="v2"))
        )
    ]

    final = next(e for e in raw_events if e["event"] == "on_chain_end" and e.get("parent_ids") == [])
    messages = final["data"]["output"]["messages"]
    assert _compacted(messages)
    assert len([m for m in messages if isinstance(m, ToolMessage)]) < 4  # older tool results were replaced
    assert messages[-1].content == "done"
    assert messages[0].content == "read the pages"  # the request stays word for word
    assert messages[1].additional_kwargs.get("lc_source") == "summarization"
    # The raw stream has the summary call; the stream the Agent turns into the chat message does not.
    assert any(SUMMARY in str(e["data"].get("output", "")) for e in raw_events if e["event"] == "on_chat_model_end")
    assert not any(SUMMARY in str(e["data"].get("output", "")) for e in adapted if e["event"] == "on_chat_model_end")


async def test_should_keep_the_messages_when_the_summary_call_fails():
    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(BrokenChat(responses=[]), WINDOW)],
    )
    state = await agent.ainvoke({"messages": [("user", "read the pages")]})
    assert not _compacted(state["messages"])
    assert len([m for m in state["messages"] if isinstance(m, ToolMessage)]) == 4
    assert state["messages"][-1].content == "done"


class RecordingChat(FakeMessagesListChatModel):
    """A summary model that records the prompts it gets."""

    prompts: list = []

    async def _agenerate(self, messages, *args, **kwargs):
        self.prompts.append(messages)
        return await super()._agenerate(messages, *args, **kwargs)


class CountingBrokenChat(FakeMessagesListChatModel):
    calls: int = 0

    async def _agenerate(self, *_args, **_kwargs):
        self.calls += 1
        msg = "provider down"
        raise RuntimeError(msg)


async def test_should_keep_the_current_request_when_the_run_has_earlier_turns():
    summarizer = RecordingChat(responses=[AIMessage(content=SUMMARY)], prompts=[])
    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )
    history = [("user", "earlier question"), ("ai", "earlier answer")]
    state = await agent.ainvoke({"messages": [*history, ("user", "read the pages")]})

    messages = state["messages"]
    assert _compacted(messages)
    assert messages[0].content == "read the pages"  # the request of this turn, not the oldest turn
    assert messages[1].additional_kwargs.get("lc_source") == "summarization"
    # The summary input is split into parts to fit, and each part holds the request.
    assert all("read the pages" in str(prompt) for prompt in summarizer.prompts)


async def test_should_try_a_failed_compaction_only_once_in_a_run():
    summarizer = CountingBrokenChat(responses=[])
    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )
    state = await agent.ainvoke({"messages": [("user", "read the pages")]})
    assert state["messages"][-1].content == "done"
    assert summarizer.calls == 1


async def test_should_stop_compacting_when_the_current_request_fills_most_of_the_window():
    summarizer = RecordingChat(responses=[AIMessage(content=SUMMARY)], prompts=[])
    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )
    request = "find the error in this log: " + "z" * 4_800  # about 1,200 tokens, 60% of the window

    state = await agent.ainvoke({"messages": [("user", request)]})

    assert state["messages"][-1].content == "done"
    assert len(summarizer.prompts) == 1  # one attempt for the run, not one on every model step
    assert state["messages"][0].content == request


async def test_should_time_out_a_summary_call_that_hangs():
    import asyncio

    from lfx.components.models_and_agents.agent_helpers import in_run_compaction_middleware as module

    class HangingChat(FakeMessagesListChatModel):
        async def _agenerate(self, *_args, **_kwargs):
            await asyncio.Event().wait()

    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(HangingChat(responses=[]), WINDOW)],
    )
    with patch.object(module, "FOLD_TIMEOUT_SECONDS", 0.05):
        state = await agent.ainvoke({"messages": [("user", "read the pages")]})
    assert not _compacted(state["messages"])
    assert state["messages"][-1].content == "done"


async def test_should_pause_and_resume_tool_approval_after_a_compaction():
    summarizer = FakeMessagesListChatModel(responses=[AIMessage(content=SUMMARY)])
    agent = create_agent(
        model=_main_model([_call("publish", {"text": "report"}, "call_pub"), AIMessage(content="published")]),
        tools=[read_page, publish],
        middleware=[
            InRunCompactionMiddleware(summarizer, WINDOW),
            HumanInTheLoopMiddleware(interrupt_on={"publish": True}),
        ],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t1"}}

    paused = await agent.ainvoke({"messages": [("user", "read, then publish")]}, config=config)
    assert "__interrupt__" in paused
    assert _compacted(paused["messages"])

    resumed = await agent.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config=config)
    tool_results = [m.content for m in resumed["messages"] if isinstance(m, ToolMessage)]
    assert "published report" in tool_results
    assert resumed["messages"][-1].content == "published"


async def test_should_show_the_compaction_in_the_chat_message_while_the_run_streams():
    summarizer = FakeMessagesListChatModel(responses=[AIMessage(content=SUMMARY)])
    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )
    seen: list[list[str]] = []

    async def send_message(message, *, skip_db_update=False):
        seen.append([e.state for e in message.properties.context_events or []])
        if skip_db_update:
            return message
        # A stored publish comes back from the database row. The v1 projection drops flat content blocks of
        # a run without tools, so the indicator must not depend on content_blocks.
        return Message(
            text=message.text,
            sender=message.sender,
            sender_name=message.sender_name,
            properties=message.properties.model_dump(),
            content_blocks=[],
        )

    stream = adapt_graph_events_to_executor_shape(
        agent.astream_events({"messages": [("user", "read the pages")]}, version="v2")
    )
    final = await process_agent_events(
        stream, Message(text="", sender="Machine", sender_name="AI", content_blocks=[]), send_message
    )

    # The chat sees the compaction while it runs, then the same event when it is done.
    assert ["running"] in seen
    (event,) = final.properties.context_events
    assert event.kind == "compaction"
    assert event.state == "done"
    assert event.tokens_after < event.tokens_before
    assert SUMMARY not in final.text


class RecordingToolChat(ToolCapableFakeChat):
    """A main model that records the messages of each call."""

    calls: list = []

    async def _agenerate(self, messages, *args, **kwargs):
        self.calls.append(messages)
        return await super()._agenerate(messages, *args, **kwargs)


def _parallel_reads(count: int) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"id": f"call_{i}", "name": "read_page", "args": {"page": i}, "type": "tool_call"} for i in range(count)
        ],
    )


@pytest.mark.parametrize(
    ("history", "summary_calls"),
    [
        pytest.param([], 0, id="no-history"),
        # Reach the summary trigger before the model issues the parallel calls.
        pytest.param([("user", "x" * 6_400), ("ai", "noted")], 1, id="after-summary-failure"),
    ],
)
async def test_should_fit_one_step_of_parallel_tool_results_that_passes_the_window(history, summary_calls):
    # LE-3489-13: one step reads many large pages. AI/tool pairs cannot be split, so the summary alone
    # cannot make that step smaller.
    main = RecordingToolChat(responses=[_parallel_reads(6), AIMessage(content="done")], calls=[])
    summarizer = CountingBrokenChat(responses=[])
    agent = create_agent(model=main, tools=[read_page], middleware=[InRunCompactionMiddleware(summarizer, WINDOW)])

    state = await agent.ainvoke({"messages": [*history, ("user", "read pages 0 to 5")]})

    assert state["messages"][-1].content == "done"
    assert summarizer.calls == summary_calls
    sent = main.calls[-1]
    results = [m for m in sent if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in results] == [f"call_{i}" for i in range(6)]
    assert all(f"page {i}" in m.content for i, m in enumerate(results))
    assert sum(len(m.content) for m in results) < WINDOW * 4 * 0.8  # under the trigger of the window


async def test_should_keep_fitted_tool_results_when_the_summary_is_discarded():
    # Both pages fit individually. Together with the request they exceed the window, and
    # keeping the request alongside a verbose summary makes the run even larger.
    window = 3_200
    request = "z" * 8_200
    main = RecordingToolChat(responses=[_parallel_reads(2), AIMessage(content="done")], calls=[])
    summarizer = RecordingChat(responses=[AIMessage(content="s" * 2_400)], prompts=[])
    middleware = InRunCompactionMiddleware(summarizer, window)
    agent = create_agent(model=main, tools=[read_page], middleware=[middleware])

    await agent.ainvoke({"messages": [("user", request)]})

    sent = main.calls[-1]
    assert len(summarizer.prompts) == 1
    assert not _compacted(sent)
    assert sent[0].content == request
    assert [m.tool_call_id for m in sent if isinstance(m, ToolMessage)] == ["call_0", "call_1"]
    assert middleware.token_counter(sent) < window


@tool
def read_export(page: int) -> str:
    """Return one page of a CSV export: digits and commas, about twice the tokens of words."""
    return f"page {page}\n" + "1234,5678,9012,3456\n" * 70


async def test_should_compact_dense_tool_output_before_it_passes_the_window():
    # LE-3489-13: CSV and JSON logs hold about 2 characters per token, not 4, so a 4-character estimate never
    # reaches the trigger while the real run passes the window.
    pages = [_call("read_export", {"page": i}, f"call_{i}") for i in range(3)]
    summarizer = FakeMessagesListChatModel(responses=[AIMessage(content=SUMMARY)])
    agent = create_agent(
        model=ToolCapableFakeChat(responses=[*pages, AIMessage(content="done")]),
        tools=[read_export],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )

    state = await agent.ainvoke({"messages": [("user", "read the export")]})

    assert _compacted(state["messages"])
    assert state["messages"][-1].content == "done"


class CodeKeepingChat(FakeMessagesListChatModel):
    """A summary model that keeps every page code it reads, as a real summary keeps key values."""

    async def _agenerate(self, messages, *_args, **_kwargs):
        codes = dict.fromkeys(re.findall(r"CODE-\d+|LEDGER-\d+-[A-Z]+", str(messages)))
        facts = "\n".join(f"- {code}" for code in codes)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=f"Known facts:\n{facts}"))])


NUMBER_LINE = "4821 9930 1177 6402 5513\n"
PROSE_LINE = "The annual report shows that sales grew in every region of the country this year.\n"


@pytest.mark.parametrize(("line", "chars"), [(NUMBER_LINE, 600), (PROSE_LINE, 1_100)], ids=["numbers", "prose"])
async def test_should_keep_every_page_read_in_the_run_when_it_compacts_more_than_once(line, chars):
    # LE-3489: a run reads 12 pages one at a time and compacts twice. The summary input must hold every page
    # and the earlier summary, or the model answers about the first pages from nothing.
    @tool
    def read_report(page: int) -> str:
        """Return one page of a long report."""
        return f"CODE-{page:02d}\n" + line * (chars // len(line) + 1)

    pages = [_call("read_report", {"page": i}, f"call_{i}") for i in range(1, 13)]
    main = RecordingToolChat(responses=[*pages, AIMessage(content="done")], calls=[])
    summarizer = CodeKeepingChat(responses=[])
    agent = create_agent(model=main, tools=[read_report], middleware=[InRunCompactionMiddleware(summarizer, WINDOW)])

    state = await agent.ainvoke({"messages": [("user", "read pages 1 to 12, then list every code")]})

    assert state["messages"][-1].content == "done"
    assert len({m.content for call in main.calls for m in call if _compacted([m])}) >= 2  # compacted twice or more
    sent = str(main.calls[-1])
    assert [code for code in (f"CODE-{i:02d}" for i in range(1, 13)) if code not in sent] == []


async def test_should_summarize_all_of_a_message_larger_than_a_summary_part():
    # A message larger than the room of a part is split over two parts, not cut, so its middle is summarized too.
    summarizer = RecordingChat(responses=[AIMessage(content=SUMMARY)], prompts=[])
    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )
    upload = "UPLOAD-HEAD " + "h" * 2_200 + " UPLOAD-MIDDLE " + "h" * 2_200 + " UPLOAD-TAIL"

    await agent.ainvoke({"messages": [("user", upload), ("ai", "noted"), ("user", "read the pages " + "r" * 1_600)]})

    sent = " ".join(str(p) for p in summarizer.prompts)
    assert all(marker in sent for marker in ("UPLOAD-HEAD", "UPLOAD-MIDDLE", "UPLOAD-TAIL"))


@tool
def read_ledger(page: int) -> str:
    """Return one page of a ledger: digits and commas, with a marker in the middle."""
    rows = "1234,5678,9012,3456\n" * 48
    return f"LEDGER-{page}-HEAD\n{rows}LEDGER-{page}-MIDDLE\n{rows}LEDGER-{page}-TAIL"


async def test_should_summarize_all_of_a_tool_result_larger_than_a_summary_part():
    pages = [_call("read_ledger", {"page": i}, f"call_{i}") for i in range(3)]
    summarizer = RecordingChat(responses=[AIMessage(content=SUMMARY)], prompts=[])
    agent = create_agent(
        model=ToolCapableFakeChat(responses=[*pages, AIMessage(content="done")]),
        tools=[read_ledger],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )

    await agent.ainvoke({"messages": [("user", "sum the ledger " + "r" * 1_600)]})

    sent = " ".join(str(p) for p in summarizer.prompts)
    assert all(f"LEDGER-0-{part}" in sent for part in ("HEAD", "MIDDLE", "TAIL"))


async def test_should_summarize_an_earlier_user_turn_whole_when_the_current_request_stays():
    # The current request fits the kept share, so only the earlier turn is summarized. That turn leaves the run,
    # so it is not cut like the request, which the run keeps word for word.
    summarizer = RecordingChat(responses=[AIMessage(content=SUMMARY)], prompts=[])
    agent = create_agent(
        model=ToolCapableFakeChat(responses=[AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )
    earlier = "EARLIER-HEAD " + "h" * 2_300 + " EARLIER-MIDDLE " + "h" * 2_300 + " EARLIER-TAIL"
    request = "list the codes " + "r" * 1_800

    state = await agent.ainvoke({"messages": [("user", earlier), ("ai", "noted"), ("user", request)]})

    assert summarizer.prompts
    assert "EARLIER-MIDDLE" in " ".join(str(p) for p in summarizer.prompts)
    assert request in [m.content for m in state["messages"]]


class FailingSecondCallChat(CodeKeepingChat):
    """A summary model whose second call fails, as a provider error or a timeout would."""

    calls: int = 0

    async def _agenerate(self, messages, *args, **kwargs):
        self.calls += 1
        if self.calls == 2:
            msg = "provider down"
            raise RuntimeError(msg)
        return await super()._agenerate(messages, *args, **kwargs)


async def test_should_keep_the_summarized_parts_when_a_later_part_fails():
    # The first part is summarized, then the second summary call fails. The run keeps that summary and the
    # messages of the failed part as they are, so it shrinks and loses nothing.
    pages = [_call("read_ledger", {"page": i}, f"call_{i}") for i in range(4)]
    main = RecordingToolChat(responses=[*pages, AIMessage(content="done")], calls=[])
    agent = create_agent(
        model=main,
        tools=[read_ledger],
        middleware=[InRunCompactionMiddleware(FailingSecondCallChat(responses=[]), WINDOW)],
    )

    state = await agent.ainvoke({"messages": [("user", "sum the ledger")]})

    assert state["messages"][-1].content == "done"
    assert _compacted(state["messages"])
    sent = str(main.calls[-1])
    assert all(f"LEDGER-{i}-HEAD" in sent for i in range(4))
    assert len(str(main.calls[-1])) < len(str(max(main.calls, key=lambda c: len(str(c)))))


@pytest.mark.parametrize("share", [0.5, 0.7])
async def test_should_keep_the_summary_input_under_its_limit_when_the_request_is_large(share):
    summarizer = RecordingChat(responses=[AIMessage(content=SUMMARY)], prompts=[])
    agent = create_agent(
        model=_main_model([AIMessage(content="done")]),
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(summarizer, WINDOW)],
    )
    request = "find the error in this log: " + "z" * int(WINDOW * share * 4) + " LOG-END"

    state = await agent.ainvoke({"messages": [("user", request)]})

    assert state["messages"][-1].content == "done"
    assert state["messages"][0].content == request  # the run keeps the request word for word
    template = len(COMPACTION_PROMPT.format(messages="")) // 4
    assert all(len(str(p)) // 4 - template <= WINDOW * 0.6 * 1.1 for p in summarizer.prompts)
    assert all("LOG-END" in str(p) for p in summarizer.prompts)  # the request is cut in the middle


async def test_should_count_the_compaction_call_in_the_run_token_usage():
    from lfx.base.agents.token_callback import TokenUsageCallbackHandler

    def with_usage(message: AIMessage, tokens: int) -> AIMessage:
        message.usage_metadata = {"input_tokens": tokens, "output_tokens": 1, "total_tokens": tokens + 1}
        return message

    summary = with_usage(AIMessage(content=SUMMARY), 1_000)
    main = _main_model([AIMessage(content="done")])
    main.responses = [with_usage(m, 10) for m in main.responses]
    agent = create_agent(
        model=main,
        tools=[read_page],
        middleware=[InRunCompactionMiddleware(FakeMessagesListChatModel(responses=[summary]), WINDOW)],
    )
    usage = TokenUsageCallbackHandler()
    await agent.ainvoke({"messages": [("user", "read the pages")]}, config={"callbacks": [usage]})

    # Five answer calls of 10 input tokens, plus 1,000 for each summary call. The summary input passes its limit,
    # so it is summarized in two parts.
    assert usage.get_usage().input_tokens == 5 * 10 + 2 * 1_000
