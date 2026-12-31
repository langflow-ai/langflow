"""Find secrets and risky URLs in the text of a flow's fields, and mask what the report shows.

Every sample that leaves this module is masked: a scan report must not become a
second copy of the secret it found. Patterns start where a run of their own
characters starts, and a private key's body stops at the next dash run, so a long
hostile string stays linear. Each field is read up to ``MAX_SCAN_CHARS``.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_plus, urlsplit

from lfx.mcp.flow_scan.personal_data import ANY_URL, hide_encoded_personal, mark, personal_spans
from lfx.utils.secrets import is_secret_name
from lfx.utils.ssrf_protection import is_ip_blocked

if TYPE_CHECKING:
    from collections.abc import Callable

MAX_SCAN_CHARS = 200_000
MAX_HITS_PER_FIELD = 20
DUMMY_VALUES = frozenset(
    {"test", "testing", "dummy", "changeme", "password", "secret", "example", "placeholder", "none", "null"}
    | {"pass", "pwd", "yourpassword", "mypassword"}
)

_RUN_START = r"(?<![A-Za-z0-9_-])"
_SHOW_ENDS_FROM = 16
_MAX_HEADER_DEPTH = 4
MIN_SECRET = 8
_PEM_LABEL = r"(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"


@dataclass(frozen=True)
class Hit:
    kind: str
    sample: str


_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Anthropic API key", re.compile(_RUN_START + r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI-style API key", re.compile(_RUN_START + r"sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}")),
    ("AWS access key", re.compile(r"(?<![0-9A-Z])(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])")),
    ("GitHub token", re.compile(_RUN_START + r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("GitLab token", re.compile(_RUN_START + r"glpat-[A-Za-z0-9_-]{20,}")),
    ("Slack token", re.compile(_RUN_START + r"xox[abposr]-[A-Za-z0-9-]{10,}")),
    ("Slack webhook", re.compile(r"https://hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_-]{20,}")),
    ("Discord webhook", re.compile(r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]{30,}")),
    ("Telegram bot token", re.compile(r"(?<!\d)\d{8,10}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])")),
    ("Google API key", re.compile(_RUN_START + r"AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])")),
    ("Stripe live key", re.compile(_RUN_START + r"(?:sk|rk)_live_[A-Za-z0-9]{20,}")),
    ("Hugging Face token", re.compile(_RUN_START + r"hf_[A-Za-z0-9]{30,}")),
    ("Groq API key", re.compile(_RUN_START + r"gsk_[A-Za-z0-9]{30,}")),
    ("Astra DB token", re.compile(_RUN_START + r"AstraCS:[A-Za-z0-9]{20,}:[0-9a-f]{32,}")),
    ("Tavily API key", re.compile(_RUN_START + r"tvly-[A-Za-z0-9-]{20,}")),
    ("NVIDIA API key", re.compile(_RUN_START + r"nvapi-[A-Za-z0-9_-]{30,}")),
    ("xAI API key", re.compile(_RUN_START + r"xai-[A-Za-z0-9]{40,}")),
    ("Notion token", re.compile(_RUN_START + r"ntn_[A-Za-z0-9]{40,}")),
    ("SendGrid API key", re.compile(_RUN_START + r"SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{20,}")),
    ("Pinecone API key", re.compile(_RUN_START + r"pcsk_[A-Za-z0-9_]{40,}")),
    ("Perplexity API key", re.compile(_RUN_START + r"pplx-[A-Za-z0-9]{40,}")),
    ("Firecrawl API key", re.compile(_RUN_START + r"fc-[a-f0-9]{32}(?![A-Za-z0-9])")),
    ("Atlassian API token", re.compile(_RUN_START + r"ATATT3[A-Za-z0-9_=-]{50,}")),
    ("LangSmith API key", re.compile(_RUN_START + r"lsv2_(?:pt|sk)_[a-f0-9]{32}_[a-f0-9]{10}")),
    ("Supabase token", re.compile(_RUN_START + r"sbp_[a-f0-9]{40}")),
    ("Databricks token", re.compile(_RUN_START + r"dapi[a-f0-9]{32}(?:-\d)?(?![A-Za-z0-9])")),
    ("Replicate API token", re.compile(_RUN_START + r"r8_[A-Za-z0-9]{37}(?![A-Za-z0-9])")),
    ("npm token", re.compile(_RUN_START + r"npm_[A-Za-z0-9]{36}(?![A-Za-z0-9])")),
    ("Docker Hub token", re.compile(_RUN_START + r"dckr_pat_[A-Za-z0-9_-]{27,}")),
    ("HashiCorp Vault token", re.compile(_RUN_START + r"hvs\.[A-Za-z0-9_-]{24,}")),
    ("Google OAuth client secret", re.compile(_RUN_START + r"GOCSPX-[A-Za-z0-9_-]{28}")),
    ("Slack app token", re.compile(_RUN_START + r"xapp-\d-[A-Z0-9]+-\d+-[a-f0-9]{32,}")),
    ("Stripe webhook secret", re.compile(_RUN_START + r"whsec_[A-Za-z0-9]{24,}")),
    ("Stripe test key", re.compile(_RUN_START + r"(?:sk|rk)_test_[A-Za-z0-9]{20,}")),
    ("Notion integration secret", re.compile(_RUN_START + r"secret_[A-Za-z0-9]{43}(?![A-Za-z0-9_])")),
    ("ElevenLabs API key", re.compile(_RUN_START + r"sk_[a-f0-9]{48}(?![A-Za-z0-9])")),
    (
        "Discord bot token",
        re.compile(_RUN_START + r"[MNO][A-Za-z0-9_-]{23,25}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,38}(?![A-Za-z0-9_-])"),
    ),
    ("Airtable token", re.compile(_RUN_START + r"pat[A-Za-z0-9]{14}\.[a-f0-9]{64}")),
    ("Linear API key", re.compile(_RUN_START + r"lin_api_[A-Za-z0-9]{40}")),
    ("Shopify token", re.compile(_RUN_START + r"shp(?:at|ss|ca|pa)_[a-fA-F0-9]{32}")),
    ("PyPI token", re.compile(_RUN_START + r"pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}")),
    ("DigitalOcean token", re.compile(_RUN_START + r"do[opr]_v1_[a-f0-9]{64}")),
    ("Grafana token", re.compile(_RUN_START + r"glsa_[A-Za-z0-9]{32}_[A-Fa-f0-9]{8}")),
    ("Sentry token", re.compile(_RUN_START + r"sntrys_[A-Za-z0-9_=+/-]{50,}")),
    ("Mailgun API key", re.compile(_RUN_START + r"key-[a-f0-9]{32}(?![A-Za-z0-9])")),
    (
        "Azure client secret",
        re.compile(r"(?<![A-Za-z0-9_~.-])[A-Za-z0-9_~.-]{3}\dQ~[A-Za-z0-9_~.-]{31,34}(?![A-Za-z0-9_~.-])"),
    ),
    ("Microsoft Teams webhook", re.compile(r"https://[a-z0-9-]+\.webhook\.office\.com/webhookb2/[A-Za-z0-9@/_-]{40,}")),
    ("Zapier webhook", re.compile(r"https://hooks\.zapier\.com/hooks/catch/\d+/[a-z0-9]+")),
    ("Meta access token", re.compile(_RUN_START + r"EAA[A-Za-z0-9]{80,}")),
    (
        "HubSpot private app token",
        re.compile(_RUN_START + r"pat-(?:na|eu)1-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"),
    ),
    ("Apify API token", re.compile(_RUN_START + r"apify_api_[A-Za-z0-9]{30,}")),
    ("Google OAuth access token", re.compile(_RUN_START + r"ya29\.[A-Za-z0-9_-]{30,}")),
    (
        "private key",
        re.compile(r"-----BEGIN " + _PEM_LABEL + r"(?:(?!-----)[\s\S]){0,20000}(?:-----END " + _PEM_LABEL + ")?"),
    ),
    (
        "JSON Web Token",
        re.compile(_RUN_START + r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ),
)
# Documentation samples and placeholders shaped like real keys: a word set apart (``sk-your-key-here``), a run
# of x or *, the AWS docs key that ends in EXAMPLE, or the jwt.io sample token's payload.
_SAMPLE_KEY = re.compile(
    r"(?i)(?<![a-z0-9])(?:your|here|example|sample|dummy|placeholder|insert|redacted|fake|test)(?![a-z0-9])|"
    r"x{5,}|\*{3,}|0{8,}|EXAMPLE$|eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ"
)
_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|"
    r"client[_-]?secret|secret[_-]?access[_-]?key|secret[_-]?key|private[_-]?key|account[_-]?key|pgpassword|"
    r"token)[\"']?[ \t]{0,8}[:=]"
    r"[ \t]{0,8}[\"']?([^\s\"'{}<>,;]{8,})"
)
# "Bearer", "Token" and "Basic" are ordinary words; they name a credential only after Authorization.
_AUTH_HEADER = re.compile(
    r"(?i)authorization[\"']?[ \t]{0,8}[:=][ \t]{0,8}[\"']?(?:bearer|token|basic)[ \t]{1,8}([A-Za-z0-9._~+/=-]{8,})"
)
_BEARER = re.compile(r"(?i)(?<![A-Za-z0-9])bearer[ \t]{1,8}([A-Za-z0-9._~+/=-]{16,})")
# Only curl's -u is a login; docker and kubectl take a user id there (``-u 1000:1000``).
_CURL_USER = re.compile(
    r"(?<![A-Za-z0-9-])curl\b(?:[^\n]|\\\n){0,300}?[ \t](?:-u[ \t]*|--user(?:[ \t]+|=))[\"']?([^\s:\"']{1,64}):"
    r"([^\s\"']{4,})"
)
_CLI_FLAG = re.compile(
    r"(?<![A-Za-z0-9-])--(?:api-?key|token|password|secret|access-token|auth-token)[ \t]+[\"']?([^\s\"'-][^\s\"']{7,})"
)
_PLACEHOLDER = re.compile(r"^[A-Z][A-Z0-9_-]*$|^\$|^\*+$|^[xX]{4,}$|^<[^>]*>$|^\{")
# ``self.token``, ``os.environ["X"]`` and ``b64encode(raw)``: code that reads a secret, not the secret.
_CODE_VALUE = re.compile(r"^[A-Za-z_]\w*(?:(?:\.[A-Za-z_]\w*)+(?:[(\[].*)?|[(\[].*)$")
_LETTER = re.compile(r"[A-Za-z]")
_DIGIT = re.compile(r"\d")

# User info read by hand when the standard parser gives up (a ``[`` or a ``/`` in the password); a port such as
# ``:443/`` followed by an ``@`` in the path is not a password.
_USER_INFO = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://([^/:@\s]*):((?!\d+/)[^@\s]+)@")
_SECRET_PARAMS = {
    "api_key",
    "apikey",
    "key",
    "token",
    "access_token",
    "auth",
    "secret",
    "client_secret",
    "password",
    "sig",
    "signature",
    "x-amz-signature",
    "x-amz-security-token",
    "x-goog-signature",
    "api-key",
    "x-api-key",
    "access_key",
    "appid",
}
_INTERNAL_NAMES = ("localhost", "metadata.google.internal", "metadata")
_BARE_HOST = re.compile(r"[a-z0-9][a-z0-9-]*")


def mask(value: str, *, show_ends: bool = True) -> str:
    """Hide a secret; long keys keep their first 4 and last 2 characters, which name the key type."""
    if not show_ends or len(value) < _SHOW_ENDS_FROM:
        return f"[hidden, {len(value)} chars]"
    return f"{value[:4]}…{value[-2:]} ({len(value)} chars)"


def field_text(value: Any, limit: int = MAX_SCAN_CHARS) -> str:
    """Flatten a field value (text, table rows, dicts) into one string of at most ``limit`` characters."""
    parts: list[str] = []
    size = 0
    stack: list[Any] = [value]
    while stack and size < limit:
        item = stack.pop()
        if isinstance(item, str):
            parts.append(item)
            size += len(item) + 1
        elif isinstance(item, dict):
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, (list, tuple)):
            stack.extend(reversed(item))
    return "\n".join(parts)[:limit]


def is_sample_value(value: str) -> bool:
    """A placeholder or a documentation sample shaped like a key (``sk-your-key-here``, ``AKIA...EXAMPLE``)."""
    return bool(_SAMPLE_KEY.search(value))


def _looks_like_password(value: str) -> bool:
    return not _PLACEHOLDER.search(value) and bool(_LETTER.search(value)) and bool(_DIGIT.search(value))


def _looks_like_assigned_secret(value: str) -> bool:
    return _looks_like_password(value) and not _CODE_VALUE.match(value) and not _SAMPLE_KEY.search(value)


def _looks_like_token(value: str) -> bool:
    """After ``Authorization:``, base64 credentials need no digit, only letters of both cases."""
    mixed_case = any(char.isupper() for char in value) and any(char.islower() for char in value)
    return _looks_like_password(value) or (not _PLACEHOLDER.search(value) and mixed_case)


def _first_group(test: Callable[[str], bool]) -> Callable[[re.Match[str]], int]:
    """The group that holds the credential when ``test`` says the text there is one, else 0."""
    return lambda match: 1 if test(match.group(1)) else 0


def _curl_password(match: re.Match[str]) -> int:
    user, password = match.group(1), match.group(2)
    return 0 if password.isdigit() or _dummy_login(user, password) else 2


_CONTEXT_CHECKS: tuple[tuple[str, re.Pattern[str], Callable[[re.Match[str]], int]], ...] = (
    ("password or key in plain text", _ASSIGNMENT, _first_group(_looks_like_assigned_secret)),
    ("credential in an Authorization header", _AUTH_HEADER, _first_group(_looks_like_token)),
    ("bearer token", _BEARER, _first_group(_looks_like_password)),
    ("user and password in a curl command", _CURL_USER, _curl_password),
    ("key passed as a command-line flag", _CLI_FLAG, _first_group(_looks_like_assigned_secret)),
)


def _known_keys(text: str, taken: bytearray) -> list[Hit]:
    hits: list[Hit] = []
    for kind, pattern in _SECRET_PATTERNS:
        for match in pattern.finditer(text):
            if taken[match.start()]:
                continue
            mark(taken, *match.span())
            # A private key block can hold any short word by chance; a Stripe test key names itself "test".
            body = match.group(0).partition("_test_")[2] if kind == "Stripe test key" else match.group(0)
            sample = kind != "private key" and _SAMPLE_KEY.search(body)
            if not sample:
                hits.append(Hit(kind, mask(match.group(0))))
    return hits


def _named_credentials(text: str, taken: bytearray) -> list[Hit]:
    hits: list[Hit] = []
    for kind, pattern, credential_group in _CONTEXT_CHECKS:
        for match in pattern.finditer(text):
            group = credential_group(match)
            if not group or taken[match.start(group)]:
                continue
            mark(taken, *match.span(group))
            hits.append(Hit(kind, mask(match.group(group), show_ends=False)))
    return hits


def find_secrets(text: str) -> list[Hit]:
    """Keys of a known format anywhere, and credentials named in the text outside URLs (URLs have their own rule)."""
    taken = bytearray(len(text) + 1)
    hits = _known_keys(text, taken)
    for match in ANY_URL.finditer(text):
        mark(taken, *match.span())
    return (hits + _named_credentials(text, taken))[:MAX_HITS_PER_FIELD]


def _row(item: Any) -> tuple[str, Any] | None:
    """A ``{"key": ..., "value": ...}`` or ``{"name": ..., "value": ...}`` row as ``(name, value)``."""
    if not isinstance(item, dict) or "value" not in item:
        return None
    name = item.get("key") or item.get("name")
    return (name, item.get("value")) if isinstance(name, str) else None


def header_pairs(value: Any, depth: int = 0) -> list[tuple[str, Any]]:
    """``(name, value)`` pairs from header dicts and ``{"key": ..., "value": ...}`` rows, nested ones included."""
    if depth > _MAX_HEADER_DEPTH:
        return []
    pairs: list[tuple[str, Any]] = []
    rows = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else []
    for name, item in rows:
        row = _row(item)
        if row is not None:
            pairs.append(row)
        elif isinstance(item, (dict, list)):
            pairs += header_pairs(item, depth + 1)
        elif isinstance(name, str):
            pairs.append((name, item))
    return pairs


def header_credentials(value: Any) -> list[Hit]:
    """Credentials typed under a secret name (``X-API-Key``, ``DB_PASSWORD``, ``dsn``), at any nesting."""
    hits = []
    for name, item in header_pairs(value):
        if not isinstance(item, str) or not is_secret_name(name.strip()):
            continue
        secret = item[:MAX_SCAN_CHARS].strip().rsplit(" ", 1)[-1]
        if len(secret) >= MIN_SECRET and _looks_like_token(secret) and not _SAMPLE_KEY.search(secret):
            hits.append(Hit(f"credential under {name.strip()}", mask(secret, show_ends=False)))
    return hits[:MAX_HITS_PER_FIELD]


def _secret_query_pairs(query: str) -> list[tuple[str, str, str]]:
    """Raw ``name=value`` pairs whose name is a credential; ``&amp;`` from HTML text counts as ``&``."""
    pairs = []
    for raw in query.split("&"):
        name, sep, value = raw.partition("=")
        clean = unquote_plus(name.rsplit(";", 1)[-1]).strip().lower()
        if sep and value and clean in _SECRET_PARAMS:
            pairs.append((raw, clean, value))
    return pairs


def _mask_group(match: re.Match[str], group: int) -> str:
    if not group:
        return match.group(0)
    start, end = match.start(group) - match.start(), match.end(group) - match.start()
    whole = match.group(0)
    return whole[:start] + mask(match.group(group), show_ends=False) + whole[end:]


def _hide_query(query: str) -> str:
    redacted = []
    for raw in query.split("&"):
        name, sep, value = raw.partition("=")
        clean = unquote_plus(name.rsplit(";", 1)[-1]).strip().lower()
        hidden = sep and value and clean in _SECRET_PARAMS
        redacted.append(f"{name}=[hidden]" if hidden else raw)
    return "&".join(redacted)


def _login(url: str) -> tuple[str | None, str | None]:
    """The user and password a URL carries, read by hand when the standard parser gives up."""
    try:
        parts = urlsplit(url)
        if parts.password:
            return parts.username, parts.password
    except ValueError:
        pass
    match = _USER_INFO.match(url)
    return (match.group(1), match.group(2)) if match else (None, None)


def _redact_url(match: re.Match[str]) -> str:
    url = hide_encoded_personal(match.group(0))
    _, password = _login(url)
    if password:
        url = url.replace(f":{password}@", ":[hidden]@", 1)
    head, mark, rest = url.partition("?")
    if not mark:
        return url
    query, hash_mark, fragment = rest.partition("#")
    return f"{head}?{_hide_query(query)}{hash_mark}{fragment}"


def hide_known_keys(text: str, shown: str = "[hidden]") -> str:
    """Replace every key of a known format in ``text``, and nothing else."""
    for _, pattern in _SECRET_PATTERNS:
        text = pattern.sub(shown, text)
    return text


def redact_sensitive_text(text: str) -> str:
    """Replace every secret and every copy of personal data in ``text`` with its masked form."""
    for _, pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: mask(m.group(0)), text)
    text = ANY_URL.sub(_redact_url, text)
    for _, pattern, credential_group in _CONTEXT_CHECKS:
        text = pattern.sub(lambda m, find=credential_group: _mask_group(m, find(m)), text)
    pieces: list[str] = []
    cursor = 0
    spans = personal_spans(text, limit=len(text) + 1, skip_url_hosts=False)
    for found in sorted(spans, key=lambda item: item.start):
        pieces += [text[cursor : found.start], found.sample]
        cursor = found.end
    pieces.append(text[cursor:])
    return "".join(pieces)


def urls_in(text: str) -> list[str]:
    return [match.group(0).rstrip(".,;)]}") for match in ANY_URL.finditer(text)][:MAX_HITS_PER_FIELD]


def _dummy_login(user: str | None, password: str) -> bool:
    dummy = password.lower() in DUMMY_VALUES or password == user or bool(_SAMPLE_KEY.search(password))
    return dummy or bool(_PLACEHOLDER.search(password))


def url_credentials(url: str) -> str:
    """The kind of credential a URL carries in its user info or query, or ``""``.

    A known key format in the query is left to the text rule, which names the key type.
    """
    user, password = _login(url)
    if password and not _dummy_login(user, password):
        return "user and password in the URL"
    for _, name, value in _secret_query_pairs(url.partition("?")[2].partition("#")[0]):
        if len(value) < MIN_SECRET or not _looks_like_assigned_secret(value) or value.startswith("%7B"):
            continue
        if not any(pattern.search(value) for _, pattern in _SECRET_PATTERNS):
            return f"'{name}' query parameter"
    return ""


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Plain, short (``127.1``) and numeric (``2130706433``) forms, as the network stack reads them."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def internal_host(url: str) -> str:
    """The host if the URL points at this machine, a private network, a cloud metadata service or a bare name.

    A name without a dot (``mcp-server``, ``db``) resolves only inside the server's own network.
    """
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    if not host:
        return ""
    if host in _INTERNAL_NAMES or host.endswith((".internal", ".local", ".localhost")):
        return host
    address = _parse_ip(host)
    if address is not None:
        return host if is_ip_blocked(address) else ""
    return host if _BARE_HOST.fullmatch(host) else ""
