"""Find personal data in text: email addresses, CPF, card and bank numbers, SSNs and phone numbers.

Every sample that leaves this module is masked. One mark per character keeps the
overlap checks constant-time, so a field full of numbers stays linear.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from urllib.parse import unquote_plus

# Personal data is counted further than secrets: a table of 500 customers is worse than one address.
MAX_PII_COUNT = 1_000

_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,4}\.[A-Za-z]{2,24}\b")
_EXAMPLE_DOMAINS = re.compile(
    r"(^|\.)(example\.(com|org|net)|test\.com|domain\.com|email\.com|company\.com|yourcompany\.com|acme\.com|"
    r"sample\.com|localhost)$",
    re.IGNORECASE,
)
_ROLE_MAILBOX = re.compile(
    r"^(support|suporte|info|contact|contato|help|ajuda|hello|sales|vendas|team|admin|noreply|no-reply|"
    r"security|privacy|privacidade|billing|financeiro|careers|jobs|press|marketing|atendimento|sac)$",
    re.IGNORECASE,
)
# A separator only joins numbers when a digit follows it, so a sentence's final period still ends a match.
_NUMBER_START = r"(?<!\w)(?<!\w[./-])"
_NUMBER_END = r"(?!\w)(?![./-]\w)"
_CPF = re.compile(_NUMBER_START + r"\d{3}\.?\d{3}\.?\d{3}-?\d{2}" + _NUMBER_END)
# Numbers glued to letters are hashes, ids and UUIDs, and a "+" starts a phone number, not a card.
_CARD = re.compile(r"(?<![\w+-])\d(?:[ -]?\d){12,18}(?![\w-])")
_SSN = re.compile(r"(?<![\w-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\w-])")
# A URL's path segments, query names and values, and fragment pieces.
_URL_PART = re.compile(r"[^/?&#;=\s]+")
# With a country code, or an area code set off by brackets or a space: never a bare run of digits.
_PHONE = re.compile(
    r"(?<![\w+])(?:\+\d{1,3}[ -]?\(?\d{2}\)?[ -]?\d{4,5}[ -]?\d{4}"
    r"|(?:\(0?[1-9]\d\)[ -]?|0?[1-9]\d[ -])(?:9\d{4}|[2-5]\d{3})[ -]?\d{4})(?![\w-])"
)
_US_PHONE = re.compile(r"(?<![\w+(-])(?:\+?1[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}(?![A-Za-z0-9])")
ANY_URL = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{1,31}://[^\s\"'<>`]+")
# The scheme, user info and host of a URL: an address there names a login or a server, not a person to protect.
_URL_HOST = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{1,31}://[^\s\"'<>`/?#]*")
_MIN_CARD_DIGITS = 13
_CPF_DIGITS = 11
# Published test numbers of the card networks and payment providers: they belong to nobody.
_TEST_CARDS = frozenset(
    {
        "4242424242424242",
        "4111111111111111",
        "4012888888881881",
        "4000056655665556",
        "5555555555554444",
        "5105105105105100",
        "2223003122003222",
        "378282246310005",
        "371449635398431",
        "6011111111111117",
        "4000000000000002",
        "4000002500003155",
        "5200828282828210",
    }
)
# Textbook examples that documentation and tests reuse; they belong to nobody.
_SAMPLE_NUMBERS = frozenset(
    {
        "123456789",
        "078051120",
        "219099999",
        "DE89370400440532013000",
        "GB82WEST12345698765432",
        "GB29NWBK60161331926819",
        "NL91ABNA0417164300",
        "FR1420041010050500013M02606",
        "12345678909",
        "11144477735",
    }
)
STRONG_PII = frozenset({"CPF", "payment card number", "US Social Security number", "bank account number (IBAN)"})


_Check = tuple[re.Pattern[str], str, Callable[[str], bool] | None, int]


@dataclass(frozen=True)
class Personal:
    start: int
    end: int
    kind: str
    sample: str


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def cpf_is_valid(text: str) -> bool:
    digits = _digits(text)
    if len(digits) != _CPF_DIGITS or len(set(digits)) == 1 or digits in _SAMPLE_NUMBERS:
        return False
    for size in (9, 10):
        total = sum(int(d) * (size + 1 - i) for i, d in enumerate(digits[:size]))
        if (total * 10 % 11) % 10 != int(digits[size]):
            return False
    return True


def card_is_valid(text: str) -> bool:
    """Luhn checksum plus a major-network prefix, so order and invoice numbers rarely pass."""
    digits = _digits(text)
    if not _MIN_CARD_DIGITS <= len(digits) <= 19 or digits[0] not in "23456" or digits in _TEST_CARDS:  # noqa: PLR2004
        return False
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2  # noqa: PLR2004
        total += value
    return total % 10 == 0


def ssn_is_real(text: str) -> bool:
    return _digits(text) not in _SAMPLE_NUMBERS


def iban_is_valid(text: str) -> bool:
    compact = text.replace(" ", "")
    if compact in _SAMPLE_NUMBERS:
        return False
    rearranged = compact[4:] + compact[:4]
    return int("".join(str(int(char, 36)) for char in rearranged)) % 97 == 1


def _card_end(text: str, start: int, end: int) -> int:
    """Where a valid card number ends inside a longer run of digits (an expiry or CVV after it), or -1."""
    cuts = [index for index in range(end, start, -1) if index == end or text[index] in " -"]
    for cut in cuts:
        if len(_digits(text[start:cut])) >= _MIN_CARD_DIGITS and card_is_valid(text[start:cut]):
            return cut
    return -1


def _mask_email(value: str) -> str:
    local, _, domain = value.partition("@")
    tld = domain.rsplit(".", 1)[-1]
    return f"{local[:1]}***@{domain[:1]}***.{tld}"


def _mask_tail(value: str, keep: int = 2) -> str:
    return f"***{_digits(value)[-keep:]}"


def mark(taken: bytearray, start: int, end: int) -> None:
    taken[start:end] = b"\x01" * (end - start)


def _free(taken: bytearray, start: int, end: int) -> bool:
    """No earlier match covers any character of this one, so masked samples never overlap."""
    return taken.find(1, start, end) == -1


_IBAN_CHECK = ((_IBAN, "bank account number (IBAN)", iban_is_valid, 4),)
_NUMBER_CHECKS = (
    (_CPF, "CPF", cpf_is_valid, 2),
    (_SSN, "US Social Security number", ssn_is_real, 4),
    (_PHONE, "phone number", None, 2),
    (_US_PHONE, "phone number", None, 2),
)


def _emails(text: str, taken: bytearray, limit: int) -> list[Personal]:
    found = []
    for match in _EMAIL.finditer(text):
        start, end = match.span()
        if not _free(taken, start, end) or len(found) >= limit:
            continue
        mark(taken, start, end)
        found.append(Personal(start, end, "email address", _mask_email(match.group(0))))
    return found


def _cards(text: str, taken: bytearray, limit: int) -> list[Personal]:
    found = []
    for match in _CARD.finditer(text):
        start, end = match.span()
        if not _free(taken, start, end) or len(found) >= limit:
            continue
        end = end if card_is_valid(match.group(0)) else _card_end(text, start, end)
        if end > start:
            mark(taken, start, end)
            found.append(Personal(start, end, "payment card number", _mask_tail(text[start:end], 4)))
    return found


def _numbers(text: str, taken: bytearray, limit: int, checks: tuple[_Check, ...]) -> list[Personal]:
    found = []
    for pattern, kind, valid, keep in checks:
        for match in pattern.finditer(text):
            start, end = match.span()
            if len(found) >= limit:
                return found
            if not _free(taken, start, end) or (valid is not None and not valid(match.group(0))):
                continue
            mark(taken, start, end)
            found.append(Personal(start, end, kind, _mask_tail(match.group(0), keep)))
    return found


def personal_spans(text: str, *, limit: int, skip_url_hosts: bool = True) -> list[Personal]:
    """Personal data in ``text``, at most ``limit`` pieces; numbers inside email addresses do not count.

    The login and host of a URL are skipped unless ``skip_url_hosts`` is off, as it is for masking; its query is
    read like any text. Bank account numbers are read before cards, whose digits they can contain.
    """
    taken = bytearray(len(text) + 1)
    for match in _URL_HOST.finditer(text) if skip_url_hosts else ():
        mark(taken, *match.span())
    found = _emails(text, taken, limit)
    found += _numbers(text, taken, limit - len(found), _IBAN_CHECK)
    found += _cards(text, taken, limit - len(found))
    found += _numbers(text, taken, limit - len(found), _NUMBER_CHECKS)
    return found


def _shared_address(address: str) -> bool:
    """Placeholder domains and role mailboxes such as support@ name no person."""
    local, _, domain = address.rpartition("@")
    return bool(_EXAMPLE_DOMAINS.search(domain) or _ROLE_MAILBOX.match(local))


def _people(text: str, *, skip_url_hosts: bool = True) -> list[Personal]:
    return [
        found
        for found in personal_spans(text, limit=MAX_PII_COUNT, skip_url_hosts=skip_url_hosts)
        if found.kind != "email address" or not _shared_address(text[found.start : found.end])
    ]


def _encoded_parts(url: str) -> Iterator[tuple[int, int, list[Personal]]]:
    """``(start, end, found)`` for each percent-encoded piece of a URL after its host that hides personal data.

    A piece is a path segment, a query name or value, or the fragment's; what the plain scan already finds in the
    piece is not counted again.
    """
    after_host = url.find("/", url.find("//") + 2 if "//" in url else 0)
    if after_host < 0:
        return
    for match in _URL_PART.finditer(url, after_host):
        raw = match.group(0)
        if "%" not in raw:
            continue
        decoded = unquote_plus(raw)
        plain = {raw[item.start : item.end] for item in _people(raw, skip_url_hosts=False)}
        found = [item for item in _people(decoded, skip_url_hosts=False) if decoded[item.start : item.end] not in plain]
        if found:
            yield match.start(), match.end(), found


def hide_encoded_personal(url: str) -> str:
    """The URL with each percent-encoded piece that hides personal data replaced."""
    pieces, cursor = [], 0
    for start, end, _ in _encoded_parts(url):
        pieces += [url[cursor:start], "[hidden]"]
        cursor = end
    return "".join([*pieces, url[cursor:]])


def find_personal_data(text: str) -> list[Personal]:
    """Every piece of personal data, counted up to ``MAX_PII_COUNT``; samples are masked.

    A URL's pieces are also read percent-decoded (``/users/maria%40gmail.com``, ``email=maria%40gmail.com``).
    """
    found = _people(text)
    for match in ANY_URL.finditer(text):
        found += [item for _, _, items in _encoded_parts(match.group(0)) for item in items]
    return found[:MAX_PII_COUNT]
