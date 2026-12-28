"""Compare the v1 /run body parser with jiter-backed decoding and validation in Pydantic.

Run from the repository root:

    uv sync --frozen --group dev --package langflow-base
    uv run --frozen --no-sync python scripts/benchmark/run_request_json.py
"""

from __future__ import annotations

import asyncio
import gc
import json
import platform
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from importlib.metadata import version
from typing import Literal, NamedTuple

from fastapi.exceptions import RequestValidationError
from langflow.api.v1.endpoints import parse_input_request_from_body
from langflow.api.v1.schemas import SimplifiedAPIRequest
from pydantic_core import from_json
from starlette.requests import Request

Parser = Callable[[Request], Awaitable[SimplifiedAPIRequest]]
OutcomeKind = Literal["parsed", "default", "422"]


class Outcome(NamedTuple):
    kind: OutcomeKind
    typed_repr: str


WARMUP_ROUNDS = 1
ROUNDS = 12
CALLS_PER_BATCH = 2000
SESSION_ID = "3fa85f64-5717-4562-b3fc-2c963f66afa6"
SUPPORT_PARAGRAPH = (
    "Order #48213 was placed on 2026-12-11 and promised for 2026-12-17. The customer asked twice whether "
    "the package left the warehouse, then asked for a refund of $86.40 if it cannot arrive before Saturday. "
)

VALID_BODIES = {
    name: json.dumps(payload).encode()
    for name, payload in {
        "short": {"input_value": "hello", "input_type": "chat", "output_type": "chat"},
        "nested_tweaks": {
            "input_value": "Where is my order #48213? It was due yesterday.",
            "input_type": "chat",
            "output_type": "chat",
            "session_id": SESSION_ID,
            "tweaks": {
                "ChatInput-k2Lf9": {"should_store_message": True},
                "OpenAIModel-Xb7Qp": {
                    "model_name": "gpt-4o-mini",
                    "temperature": 0.2,
                    "max_tokens": 512,
                    "model_kwargs": {"top_p": 0.9, "stop": ["\n\nUser:"]},
                },
                "Prompt-Zr8Wd": {"template": "Answer using {context}", "context": "Orders ship in 2 days."},
                "Memory-Q1mT4": {"n_messages": 20, "order": "Ascending"},
            },
        },
        "many_components": {
            "input_value": "Run the nightly enrichment.",
            "session_id": SESSION_ID,
            "tweaks": {
                f"Component-{index:03d}": {
                    "enabled": True,
                    "batch_size": 32,
                    "temperature": 0.1,
                    "label": f"step {index}",
                }
                for index in range(60)
            },
        },
        "long_text": {
            "input_value": SUPPORT_PARAGRAPH * 300,
            "session_id": SESSION_ID,
            "tweaks": {"Prompt-Zr8Wd": {"template": "Summarize this thread: {text}"}},
        },
    }.items()
}

PROBES = {
    "empty_object": b"{}",
    "null_tweaks": b'{"session_id": "s1", "tweaks": null}',
    "duplicate_key": b'{"session_id": "s1", "session_id": "s2"}',
    "trailing_whitespace": b'{"input_value": "hello"}\r\n',
    "finite_numbers": b'{"tweaks":{"Model-1":{"values":[0.30000000000000004,1e99,-0.0]}}}',
    "long_digits_in_string": b'{"input_value": "1234567890123456789"}',
    "bad_field": b'{"input_value": {"nested": "not a string"}, "session_id": "s1"}',
    "malformed": b'{"input_value": "unterminated',
    "lone_surrogate": rb'{"input_value": "\ud800"}',
    "trailing_garbage": b'{"session_id": "s1"} extra',
    "non_object": b'["hello"]',
    "invalid_utf8": b'{"input_value": "\xff"}',
    "ignored_nonfinite_with_session_id": b'{"session_id": "s1", "unknown_field": NaN}',
    "negative_infinity_in_tweaks": b'{"tweaks": {"Model-1": {"temperature": -Infinity}}}',
    "signed_exponent_overflow": b'{"tweaks": {"Model-1": {"temperature": 1E+400}}}',
    "duplicate_key_hiding_overflow": b'{"session_id": 1e400, "session_id": "s1"}',
    "huge_positive_integer_in_tweaks": b'{"tweaks": {"Model-1": {"seed": 18446744073709551616}}}',
    "huge_negative_integer_in_tweaks": b'{"tweaks": {"Model-1": {"seed": -18446744073709551616}}}',
}

NORMALIZE_DIGITS_EXPONENT_AND_SIGN = bytes.maketrans(b"123456789E-", b"000000000e+")
NINETEEN_DIGITS = b"0" * 19
THREE_DIGIT_EXPONENT = b"0e000"
SIGNED_THREE_DIGIT_EXPONENT = b"0e+000"
DEFAULT_DUMP = repr(SimplifiedAPIRequest().model_dump())


def has_numeric_risk_pattern(body: bytes) -> bool:
    """Look for non-finite numbers that orjson rejects and large integers it converts to floats."""
    if b"NaN" in body or b"Infinity" in body:
        return True
    shape = body.translate(NORMALIZE_DIGITS_EXPONENT_AND_SIGN)
    return NINETEEN_DIGITS in shape or THREE_DIGIT_EXPONENT in shape or SIGNED_THREE_DIGIT_EXPONENT in shape


def decode_then_validate(body: bytes) -> SimplifiedAPIRequest:
    return SimplifiedAPIRequest(**from_json(body, allow_inf_nan=False))


def candidate(validate: Callable[[bytes], SimplifiedAPIRequest], *, guarded: bool = False) -> Parser:
    async def parse(http_request: Request) -> SimplifiedAPIRequest:
        content_type = (http_request.headers.get("content-type") or "").lower()
        if content_type.startswith("multipart/form-data"):
            return await parse_input_request_from_body(http_request)
        body = await http_request.body()
        if not body or (guarded and has_numeric_risk_pattern(body)):
            return await parse_input_request_from_body(http_request)
        try:
            return validate(body)
        except (ValueError, TypeError):
            return await parse_input_request_from_body(http_request)

    return parse


CANDIDATES: dict[str, Parser] = {
    "from_json": candidate(decode_then_validate),
    "validate_json": candidate(SimplifiedAPIRequest.model_validate_json),
    "guarded_validate_json": candidate(SimplifiedAPIRequest.model_validate_json, guarded=True),
}
VARIANTS: dict[str, Parser] = {"production": parse_input_request_from_body, **CANDIDATES}


def fresh_request(body: bytes) -> Request:
    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/run/benchmark",
        "headers": [(b"content-type", b"application/json")],
        "query_string": b"",
    }
    return Request(scope, receive)


async def outcome(parse: Parser, body: bytes) -> Outcome:
    try:
        parsed = await parse(fresh_request(body))
    except RequestValidationError as exc:
        return Outcome("422", repr(exc.errors()))
    dump = repr(parsed.model_dump())
    return Outcome("default" if dump == DEFAULT_DUMP else "parsed", dump)


async def compare_with_production(body: bytes) -> tuple[OutcomeKind, dict[str, OutcomeKind]]:
    expected = await outcome(parse_input_request_from_body, body)
    diverging = {}
    for name, parse in CANDIDATES.items():
        actual = await outcome(parse, body)
        if actual != expected:
            diverging[name] = actual.kind
    return expected.kind, diverging


async def report_compatibility() -> None:
    print("\nCompatibility probes: production's outcome, then 'same' or what each candidate did instead")
    print("The guard scans even strings. All candidates retry production on decode or validation errors.")
    print("Agreement on these probes does not establish equivalence on every input.")
    print(f"{'probe':36}{'guard':>12}{'production':>12}" + "".join(f"{name:>24}" for name in CANDIDATES))
    counts = dict.fromkeys(CANDIDATES, 0)
    for probe_name, body in PROBES.items():
        expected_kind, diverging = await compare_with_production(body)
        for name in diverging:
            counts[name] += 1
        cells = [f"DIFFERS ({diverging[name]})" if name in diverging else "same" for name in CANDIDATES]
        guard = "falls back" if has_numeric_risk_pattern(body) else "passes"
        print(f"{probe_name:36}{guard:>12}{expected_kind:>12}" + "".join(f"{cell:>24}" for cell in cells))
    for name, count in counts.items():
        print(f"{name} diverges from production on {count}/{len(PROBES)} probes")


async def require_agreement_on_timed_bodies() -> None:
    failures = []
    for body_name, body in VALID_BODIES.items():
        expected_kind, diverging = await compare_with_production(body)
        if expected_kind != "parsed":
            failures.append(f"{body_name} (production outcome {expected_kind})")
        failures.extend(f"{body_name} ({name})" for name in diverging)
    if failures:
        sys.exit(f"Timed bodies must parse identically under every variant; disagreements: {', '.join(failures)}")


async def microseconds_per_call(parse: Parser, body: bytes) -> float:
    requests = [fresh_request(body) for _ in range(CALLS_PER_BATCH)]
    start = time.perf_counter_ns()
    for http_request in requests:
        await parse(http_request)
    elapsed = time.perf_counter_ns() - start
    return elapsed / CALLS_PER_BATCH / 1000


async def report_timing() -> None:
    names = list(VARIANTS)
    print(f"\nMicroseconds per call: median [min-max] over {ROUNDS} rounds, change vs production median")
    print(f"{'body':16}{'bytes':>8}{'guard':>12}  {'parser':24}{'median [min-max]':>24}{'change':>9}")
    for body_name, body in VALID_BODIES.items():
        samples: dict[str, list[float]] = {name: [] for name in names}
        for round_index in range(WARMUP_ROUNDS + ROUNDS):
            shift = round_index % len(names)
            for name in names[shift:] + names[:shift]:
                per_call = await microseconds_per_call(VARIANTS[name], body)
                if round_index >= WARMUP_ROUNDS:
                    samples[name].append(per_call)
        production_median = statistics.median(samples["production"])
        guard = "falls back" if has_numeric_risk_pattern(body) else "passes"
        label = f"{body_name:16}{len(body):>8}{guard:>12}"
        for name, values in samples.items():
            median = statistics.median(values)
            change = "-" if name == "production" else f"{median / production_median - 1:+.0%}"
            timing = f"{median:.2f} [{min(values):.2f}-{max(values):.2f}]"
            print(f"{label:36}  {name:24}{timing:>24}{change:>9}")
            label = ""


async def main() -> None:
    packages = ("fastapi", "starlette", "pydantic", "pydantic-core", "orjson")
    print(
        f"Python {platform.python_version()} on {platform.system()} {platform.machine()}; "
        + ", ".join(f"{package} {version(package)}" for package in packages)
    )
    print(
        f"{WARMUP_ROUNDS} warm-up round, then {ROUNDS} rounds of {CALLS_PER_BATCH} calls per variant, "
        "variant order rotated each round"
    )
    print("Each call gets a fresh Starlette request with the same headers and body, built before the timer starts")
    print("Only body parsing and validation are timed, with cyclic GC disabled. No routing, auth or flow execution.")
    await report_compatibility()
    await require_agreement_on_timed_bodies()
    gc_enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        await report_timing()
    finally:
        if gc_enabled:
            gc.enable()


if __name__ == "__main__":
    asyncio.run(main())
