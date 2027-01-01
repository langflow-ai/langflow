"""What each component can do, as far as the security scan is concerned.

A role is a capability that matters for a risk: reading content an attacker can
write (``untrusted``), reading the owner's data (``private``), sending data where
someone else can read it (``outbound``), changing something on purpose without
sending data out (``acts``), running code (``code``), and so on. Names are matched
on the component class and its type, normalized, so a bundle key such as
``ext:slack:SlackSendAsUserComponent@official`` and a renamed node such as
``Agent`` / ``AgentComponent`` resolve the same way, and the bundle's name
(``ext:notion:...``) names the service. Code execution follows Langflow's own list,
the one its runtime gates use. Settings that change a role, such as the CSV agent's
``allow_dangerous_code``, are applied where the node is read.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from lfx.utils.flow_validation import CODE_EXECUTION_COMPONENT_TYPES

if TYPE_CHECKING:
    from collections.abc import Iterable

UNTRUSTED = "untrusted"
PRIVATE = "private"
OUTBOUND = "outbound"
ACTS = "acts"
CODE = "code"
AGENT = "agent"
LLM = "llm"
CALLER_INPUT = "caller_input"
TRIGGER = "trigger"
MEMORY = "memory"
VECTOR = "vector"
GUARD = "guard"
HITL = "hitl"
MCP = "mcp"
FETCH = "fetch"
FILES = "files"
SQL = "sql"

_PREFIX = re.compile(r"^ext:[^:]+:")
_BUNDLE = re.compile(r"^ext:([^:]+):")
_SUFFIX = re.compile(r"@[^@]*$")

_EXACT: dict[str, frozenset[str]] = {
    "chatinput": frozenset({CALLER_INPUT, UNTRUSTED}),
    "textinput": frozenset({CALLER_INPUT, UNTRUSTED}),
    "webhook": frozenset({TRIGGER, UNTRUSTED}),
    "inboundwebhooktrigger": frozenset({TRIGGER, UNTRUSTED}),
    "url": frozenset({UNTRUSTED, OUTBOUND, FETCH}),
    "apirequest": frozenset({UNTRUSTED, OUTBOUND, FETCH}),
    "htmllinkextractor": frozenset({UNTRUSTED, FETCH}),
    "file": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "directory": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "filecontentretriever": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "doclinginline": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "doclingremote": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "oracledocloader": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "unstructured": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "csvtodata": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "jsontodata": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "gitextractor": frozenset({UNTRUSTED, PRIVATE}),
    "paddleocr": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "nvidiaingest": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "videofile": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "vlmruntranscription": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "funasrtranscription": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "assemblyaitranscriptionjobcreator": frozenset({UNTRUSTED, PRIVATE, FILES}),
    "assemblyaitranscriptionjobpoller": frozenset({UNTRUSTED, PRIVATE}),
    "assemblyaigetsubtitles": frozenset({UNTRUSTED, PRIVATE}),
    "assemblyailisttranscripts": frozenset({UNTRUSTED, PRIVATE}),
    "assemblyailemur": frozenset({LLM}),
    "langchainhubprompt": frozenset({UNTRUSTED}),
    "nvidiasystemassist": frozenset({ACTS}),
    "oracleautonomousdatabaseloader": frozenset({PRIVATE, SQL}),
    "filesystemtool": frozenset({PRIVATE, FILES}),
    "savetofile": frozenset({FILES}),
    "s3bucketuploader": frozenset({FILES}),
    "knowledge": frozenset({PRIVATE, VECTOR}),
    "knowledgebase": frozenset({PRIVATE, VECTOR}),
    "knowledgeingestion": frozenset({VECTOR}),
    "needle": frozenset({PRIVATE, VECTOR}),
    "vectararag": frozenset({PRIVATE, VECTOR}),
    "memory": frozenset({MEMORY}),
    "memorybase": frozenset({MEMORY}),
    "sql": frozenset({PRIVATE, SQL}),
    "sqlagent": frozenset({AGENT, PRIVATE, SQL}),
    "sqldatabase": frozenset({PRIVATE, SQL}),
    "sqlgenerator": frozenset({LLM}),
    "bigqueryexecutor": frozenset({PRIVATE, SQL}),
    "watsonxdatapresto": frozenset({PRIVATE, SQL}),
    "confluenttableflowreader": frozenset({PRIVATE}),
    "confluentkafkaconsumer": frozenset({UNTRUSTED, PRIVATE}),
    "confluentkafkaproducer": frozenset({OUTBOUND}),
    "olivya": frozenset({OUTBOUND}),
    "figraniumexecutetask": frozenset({OUTBOUND}),
    "figraniumlistexecutions": frozenset({PRIVATE}),
    "figraniumlisttasks": frozenset({PRIVATE}),
    "homeassistantcontrol": frozenset({ACTS}),
    "listhomeassistantstates": frozenset({PRIVATE}),
    "custom": frozenset({CODE}),
    "dotenv": frozenset({PRIVATE}),
    "googleoauthtoken": frozenset({PRIVATE}),
    "mcptools": frozenset({MCP, UNTRUSTED, OUTBOUND}),
    "mcp": frozenset({MCP, UNTRUSTED, OUTBOUND}),
    "mcpstdio": frozenset({MCP, UNTRUSTED, OUTBOUND}),
    "mcpsse": frozenset({MCP, UNTRUSTED, OUTBOUND}),
    "watsonxdatamcp": frozenset({MCP, UNTRUSTED, PRIVATE, OUTBOUND}),
    "confluentcontextengine": frozenset({MCP, UNTRUSTED, PRIVATE, OUTBOUND}),
    "a2aagent": frozenset({AGENT, UNTRUSTED, OUTBOUND}),
    "runflow": frozenset({OUTBOUND, ACTS}),
    "subflow": frozenset({OUTBOUND, ACTS}),
    "flowtool": frozenset({OUTBOUND, ACTS}),
    "agent": frozenset({AGENT, LLM}),
    "toolcallingagent": frozenset({AGENT, LLM}),
    "openaitoolsagent": frozenset({AGENT, LLM}),
    "xmlagent": frozenset({AGENT, LLM}),
    "jsonagent": frozenset({AGENT, LLM}),
    "csvagent": frozenset({AGENT, LLM, FILES}),
    "openapiagent": frozenset({AGENT, LLM, FETCH}),
    "vectorstorerouteragent": frozenset({AGENT, LLM}),
    "crewaiagent": frozenset({AGENT, LLM}),
    "sequentialtaskagent": frozenset({AGENT, LLM}),
    "languagemodel": frozenset({LLM}),
    "smartrouter": frozenset({LLM}),
    "structuredoutput": frozenset({LLM}),
    "batchrun": frozenset({LLM}),
    "decisionmodel": frozenset({LLM}),
    "llmselector": frozenset({LLM}),
    "conversationchain": frozenset({LLM}),
    "retrievalqa": frozenset({LLM}),
    "guardrailvalidator": frozenset({GUARD}),
    "guardrailvalidatorv2": frozenset({GUARD}),
    "policies": frozenset({GUARD}),
    "humaninput": frozenset({HITL}),
}

_SERVICE_NAMES = (
    "gmail|outlook|microsoft|slack|teams|discord|telegram|whatsapp|github|gitlab|bitbucket|jira|confluence|"
    "sharepoint|googledrive|googledocs|googlesheets|googlecalendar|onedrive|dropbox|salesforce|servicenow|"
    "notion|hubspot|zendesk|freshdesk|airtable|asana|linear|todoist|wrike|glean|plivo|twilio|sendgrid|mailgun|"
    "instagram|reddit|composio"
)
_SERVICES = re.compile(f"({_SERVICE_NAMES})")
_SERVICE_WORDS = re.compile(f"({_SERVICE_NAMES}|google ?drive|share ?point|one ?drive)", re.IGNORECASE)
# Fallback for names that run together in lower case, where words cannot be told apart.
_OUTBOUND_VERBS = re.compile(
    r"(send|post|reply|notify|creat|update|upload|delete|remove|write|transition|comment|addreaction|canvas|"
    r"publish|invite|forward|makecall|insert|archive|move)"
)
_READER_VERBS = re.compile(r"(read|get|search|list|fetch|loader|retriev|lookup|find|query|download|export|content)")
# Fetchers that go to a page the model or a caller picks: what they request can carry data out.
PAGE_FETCHERS = re.compile(
    r"(scrap|crawl|spider|firecrawl|olostep|agentql|apify|mrscraper|jigsawstack|rssreader|keenable|tavilyextract|"
    r"automatioreadpage|automatiotask|"
    r"^websearch$|unifiedwebsearch)"
)
# Search engines get the query, not an address the model chooses.
WEB_READERS = re.compile(
    r"(searchapi|serp|searx|tavily|duckduckgo|bingsearch|exasearch|youtube|wikipedia|wikidata|arxiv|newssearch|"
    r"perplexity|googlesearch|googleserper|yfinance|yahoofinance|automatiosearch)"
)
_VECTOR_PREFIXES = ("astradb", "cassandra", "chroma", "pinecone", "qdrant", "weaviate")

WRITE_WORDS = frozenset(
    [
        "add",
        "append",
        "approve",
        "archive",
        "assign",
        "ban",
        "block",
        "book",
        "buy",
        "cancel",
        "charge",
        "clear",
        "close",
        "comment",
        "commit",
        "create",
        "creator",
        "delete",
        "deploy",
        "disable",
        "drop",
        "edit",
        "enable",
        "exec",
        "execute",
        "follow",
        "forward",
        "grant",
        "import",
        "insert",
        "install",
        "invite",
        "invoke",
        "kill",
        "launch",
        "merge",
        "modify",
        "move",
        "mute",
        "notify",
        "order",
        "overwrite",
        "patch",
        "pay",
        "post",
        "publish",
        "purchase",
        "purge",
        "push",
        "put",
        "react",
        "refund",
        "release",
        "remove",
        "rename",
        "reply",
        "reset",
        "restore",
        "revert",
        "revoke",
        "rollback",
        "run",
        "schedule",
        "sell",
        "send",
        "sender",
        "set",
        "share",
        "sign",
        "start",
        "stop",
        "submit",
        "subscribe",
        "terminate",
        "transfer",
        "transition",
        "trigger",
        "truncate",
        "uninstall",
        "unsubscribe",
        "update",
        "upload",
        "uploader",
        "upsert",
        "wipe",
        "write",
        "writer",
    ]
)
READ_WORDS = frozenset(
    [
        "browse",
        "check",
        "content",
        "count",
        "describe",
        "download",
        "export",
        "fetch",
        "find",
        "get",
        "inspect",
        "list",
        "loader",
        "lookup",
        "query",
        "read",
        "reader",
        "retrieve",
        "retriever",
        "search",
        "show",
        "view",
        "viewer",
    ]
)
WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


def normalize_component_name(name: str) -> str:
    """``ext:slack:SlackSendAsUserComponent@official`` → ``slacksendasuser``."""
    text = _SUFFIX.sub("", _PREFIX.sub("", name or "")).strip().lower()
    text = re.sub(r"[^a-z0-9]", "", text)
    if text.endswith("component") and len(text) > len("component"):
        text = text[: -len("component")]
    return text


CODE_KEYS = frozenset(normalize_component_name(name) for name in CODE_EXECUTION_COMPONENT_TYPES)


def verb_of(name: str) -> str:
    """``write`` or ``read`` for the first verb in a name (``create_issue``, ``GmailLoader``), else ``""``."""
    for word in WORD.findall(_SERVICE_WORDS.sub(" ", _SUFFIX.sub("", _PREFIX.sub("", name or "")))):
        lowered = word.lower()
        if lowered in READ_WORDS:
            return "read"
        if lowered in WRITE_WORDS:
            return "write"
    return ""


def writes(action_name: str) -> bool:
    """``create_issue``, ``GMAIL_SEND_EMAIL`` and ``order_pizza`` write; ``fetch_order_status`` reads."""
    return verb_of(action_name) == "write"


def _fallback_verb(keys: Iterable[str]) -> str:
    action = _SERVICES.sub("", "".join(keys))
    if _OUTBOUND_VERBS.search(action) and not _READER_VERBS.search(action):
        return "write"
    return "read"


def _service_roles(names: list[str], keys: set[str], action_names: Iterable[str]) -> set[str]:
    """A SaaS component sends or reads by the first verb in its name; with no verb it reads."""
    verdict = next((found for found in map(verb_of, names) if found), "") or _fallback_verb(keys)
    roles = {OUTBOUND} if verdict == "write" else {UNTRUSTED, PRIVATE}
    for name in action_names:
        action = verb_of(name)
        roles |= {OUTBOUND} if action == "write" else {UNTRUSTED, PRIVATE} if action == "read" else set()
    return roles


def _web_roles(matchable: list[str]) -> set[str]:
    if any(PAGE_FETCHERS.search(name) for name in matchable):
        return {UNTRUSTED, FETCH, OUTBOUND}
    if any(WEB_READERS.search(name) for name in matchable):
        return {UNTRUSTED}
    return set()


def _store_roles(key: str) -> set[str]:
    if "chatmemory" in key or key.startswith("mem0"):
        return {MEMORY}
    if "vectorstore" in key or key.startswith(_VECTOR_PREFIXES):
        return {PRIVATE, VECTOR}
    if "loader" in key and "uploader" not in key:
        return {UNTRUSTED, FETCH} if "web" in key else {UNTRUSTED, PRIVATE}
    return set()


def _name_roles(key: str) -> set[str]:
    if key in _EXACT:
        return set(_EXACT[key])
    if "trigger" in key and "schedule" not in key:
        # A trigger hands over what someone else sent; it is not the owner's stored data.
        return {TRIGGER, UNTRUSTED}
    return _store_roles(key)


def _bundle(*names: str) -> str:
    """``slack`` for ``ext:slack:SlackSendAsUserComponent@official``; a bundle's name can be its service."""
    for name in names:
        match = _BUNDLE.match(name or "")
        if match:
            return match.group(1).lower()
    return ""


def _is_model(keys: set[str], *, has_model_input: bool) -> bool:
    return has_model_input or any(key.endswith("model") and "embedding" not in key for key in keys)


def _service_or_web_roles(keys: set[str], bundle: str, names: list[str], action_names: Iterable[str]) -> set[str]:
    matchable = [*keys, bundle] if bundle else list(keys)
    if any(_SERVICES.search(name) for name in matchable):
        return _service_roles(names, keys, action_names)
    return _web_roles(matchable)


def is_service(class_name: str, type_name: str) -> bool:
    """A SaaS integration (Gmail, Slack, Notion, Composio...), which works on an account someone signed in with."""
    keys = {normalize_component_name(class_name), normalize_component_name(type_name)} - {""}
    names = [*keys, _bundle(type_name, class_name)]
    return any(_SERVICES.search(name) for name in names if name) and not _is_model(keys, has_model_input=False)


def roles_for(
    class_name: str,
    type_name: str,
    *,
    has_model_input: bool = False,
    action_names: Iterable[str] = (),
) -> frozenset[str]:
    """Return the roles of a component, from its class name, its node type, its bundle and its actions."""
    keys = {normalize_component_name(class_name), normalize_component_name(type_name)} - {""}
    roles: set[str] = set()
    for key in keys:
        roles |= _name_roles(key)
    model = _is_model(keys, has_model_input=has_model_input)
    # Known components, models and triggers have their roles already; a name can still say service or web.
    if not (model or keys & _EXACT.keys() or any("trigger" in key for key in keys)):
        roles |= _service_or_web_roles(keys, _bundle(type_name, class_name), [type_name, class_name], action_names)
    # ToolGuard Policies runs code written from the owner's policy text; it guards tools rather than sending.
    if keys & CODE_KEYS and "policies" not in keys:
        roles |= {CODE, OUTBOUND}
    if model:
        roles.add(LLM)
    return frozenset(roles)
