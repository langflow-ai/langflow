"""Build flow JSON shaped like ``GET /api/v1/flows/{id}`` returns it, for the scanner tests."""

from __future__ import annotations

import itertools
from typing import Any

FLOW_ID = "0b0d6b8e-6a4e-4c32-9a51-5c0f1f6d7a10"
_ids = itertools.count(1)


def field(value: Any = "", **extra: Any) -> dict[str, Any]:
    return {"value": value, "show": True, **extra}


def node(
    type_name: str,
    *,
    class_name: str | None = None,
    name: str | None = None,
    template: dict[str, Any] | None = None,
    tool_actions: list[dict[str, Any]] | None = None,
    edited: bool = False,
    node_id: str | None = None,
) -> dict[str, Any]:
    node_id = node_id or f"{type_name}-{next(_ids)}"
    full_template = dict(template or {})
    if tool_actions is not None:
        full_template["tools_metadata"] = field(tool_actions)
    return {
        "id": node_id,
        "type": "genericNode",
        "data": {
            "id": node_id,
            "type": type_name,
            "node": {
                "display_name": name or type_name,
                "template": full_template,
                "metadata": {"component_class_name": class_name or f"{type_name}Component"},
                "edited": edited,
            },
        },
    }


def note(text: str) -> dict[str, Any]:
    note_id = f"note-{next(_ids)}"
    return {"id": note_id, "type": "noteNode", "data": {"id": note_id, "type": "note", "node": {"description": text}}}


def edge(source: dict[str, Any], target: dict[str, Any], field_name: str, output: str = "output") -> dict[str, Any]:
    return {
        "source": source["id"],
        "target": target["id"],
        "data": {
            "sourceHandle": {"id": source["id"], "name": output},
            "targetHandle": {"id": target["id"], "fieldName": field_name},
        },
    }


def tool_edge(tool: dict[str, Any], agent: dict[str, Any]) -> dict[str, Any]:
    return edge(tool, agent, "tools", output="component_as_tool")


def flow(nodes: list[dict[str, Any]], edges: list[dict[str, Any]] | None = None, **settings: Any) -> dict[str, Any]:
    return {
        "id": FLOW_ID,
        "name": "Test flow",
        "access_type": "PRIVATE",
        "data": {"nodes": nodes, "edges": edges or []},
        **settings,
    }


def chat_input() -> dict[str, Any]:
    return node("ChatInput", class_name="ChatInput", name="Chat Input", template={"session_id": field("")})


def chat_output() -> dict[str, Any]:
    return node("ChatOutput", class_name="ChatOutput", name="Chat Output", template={"session_id": field("")})


def agent(**template: Any) -> dict[str, Any]:
    fields = {"max_iterations": field(15), "n_messages": field(100), "system_prompt": field("You are helpful.")}
    fields.update({key: field(value) for key, value in template.items()})
    return node("Agent", class_name="AgentComponent", name="Agent", template=fields)


def gmail_send(**kwargs: Any) -> dict[str, Any]:
    return node("ext:gmail:GmailSendEmailComponent@official", class_name="GmailSendEmailComponent", **kwargs)


def web_search() -> dict[str, Any]:
    """A search engine: it reads results from outside and sends the query only to the search provider."""
    return node("TavilySearchComponent", class_name="TavilySearchComponent", name="Web Search")


def page_fetcher() -> dict[str, Any]:
    """Langflow's Web Search, whose RSS mode fetches a URL the model picks."""
    return node("UnifiedWebSearch", class_name="WebSearchComponent", name="Web Search")


def vector_store() -> dict[str, Any]:
    return node("ext:datastax:AstraDBVectorStoreComponent@official", class_name="AstraDBVectorStoreComponent")
