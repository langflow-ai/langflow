"""Unit tests for the NeoMundi measuring core: no real key, no socket."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest
from lfx_bundles.neomundi import neomundi_core as core

pytestmark = pytest.mark.unit

# Placeholder credential for the mocked API (not a real key).
KEY = "ct_live_secret_value_123"  # pragma: allowlist secret


def good_call(**over):
    base = {
        "response": "Paris.",
        "prompt": "Capital of France?",
        "model_name": "gpt-4o-mini",
        "total_tokens": 42,
        "latency_seconds": 1.25,
        "run_id": "run-1",
    }
    base.update(over)
    return core.Call(**base)


class FakeResponse:
    def __init__(self, body: dict, headers: dict | None = None):
        self._raw = json.dumps(body).encode()
        self.headers = headers or {}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Recorder:
    def __init__(self, response=None, error=None):
        self.requests = []
        self.response = response
        self.error = error

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        return self.response


def test_no_key_prepares_and_opens_no_socket():
    opener = Recorder()
    out = core.measure(good_call(), core.Settings(api_key=""), opener)
    assert out.status == core.PREPARED
    assert not out.submitted
    assert opener.requests == []
    assert out.payload["raw_metrics"]["token_count"] == 42


def test_submit_off_with_key_sends_nothing():
    opener = Recorder()
    out = core.measure(good_call(), core.Settings(api_key=KEY, submit=False), opener)
    assert out.status == core.PREPARED
    assert opener.requests == []
    assert "Submit is off" in out.reason


@pytest.mark.parametrize(
    ("tokens", "status"),
    [
        (None, core.NO_TOKEN_COUNT),
        ("", core.NO_TOKEN_COUNT),
        (0, core.INVALID_TOKEN_COUNT),
        (-3, core.INVALID_TOKEN_COUNT),
        (12.5, core.INVALID_TOKEN_COUNT),
        ("abc", core.INVALID_TOKEN_COUNT),
        (True, core.INVALID_TOKEN_COUNT),
        (float("nan"), core.INVALID_TOKEN_COUNT),
    ],
)
def test_token_count_is_refused_never_estimated(tokens, status):
    opener = Recorder()
    out = core.measure(good_call(total_tokens=tokens), core.Settings(api_key=KEY), opener)
    assert out.status == status
    assert opener.requests == []
    assert out.payload is None


def test_integral_float_and_numeric_string_are_read_as_is():
    assert core.token_count(42.0) == (42, None)
    assert core.token_count("42") == (42, None)


@pytest.mark.parametrize("latency", [None, "", -1, "x", True, float("inf")])
def test_latency_is_never_invented(latency):
    out = core.measure(good_call(latency_seconds=latency), core.Settings(api_key=KEY), Recorder())
    assert out.status == core.NO_LATENCY


def test_latency_seconds_become_milliseconds():
    assert core.latency_ms(1.25) == 1250.0
    assert core.latency_ms(0) == 0.0


def test_empty_answer_is_not_a_model_call():
    out = core.measure(good_call(response="   "), core.Settings(api_key=KEY), Recorder())
    assert out.status == core.NOT_A_MODEL_CALL


def test_sampling_is_deterministic_in_the_run_id():
    runs = [f"run-{i}" for i in range(400)]
    first = [core.sampled_in(r, 0.3) for r in runs]
    second = [core.sampled_in(r, 0.3) for r in runs]
    assert first == second
    assert 0.2 < sum(first) / len(first) < 0.4
    assert core.sampled_in("anything", 1)
    assert not core.sampled_in("anything", 0)


def test_sampled_out_sends_nothing():
    rate = 0.5
    run = next(f"r{i}" for i in range(100) if not core.sampled_in(f"r{i}", rate))
    opener = Recorder()
    out = core.measure(good_call(run_id=run), core.Settings(api_key=KEY, sample_rate=rate), opener)
    assert out.status == core.SAMPLED_OUT
    assert opener.requests == []


def test_submitted_request_matches_the_govern_contract():
    body = {
        "request_id": "req-1",
        "governance": {"decision": "ALLOW", "decision_basis": "obs"},
        "measurement": {"status": "measured"},
        "quality": {"stability_score": 0.91},
    }
    opener = Recorder(FakeResponse(body, {core.CONTEXT_HEADER: "ctx-9"}))
    out = core.measure(good_call(), core.Settings(api_key=KEY), opener)
    assert out.submitted
    assert out.status == core.SUBMITTED
    assert (out.request_id, out.decision, out.measurement_status, out.stability_score) == (
        "req-1",
        "ALLOW",
        "measured",
        0.91,
    )
    assert out.measurement_context_id == "ctx-9"
    request, timeout = opener.requests[0]
    assert request.full_url == "https://api.neomundi.io/v1/govern"
    assert request.get_method() == "POST"
    assert timeout == core.TIMEOUT_S
    assert request.get_header("X-api-key") == KEY
    assert KEY not in request.full_url
    sent = json.loads(request.data)
    assert sent["mode"] == "OBS"
    assert sent["source_type"] == "llm"
    assert sent["raw_metrics"] == {
        "token_count": 42,
        "latency_ms": 1250.0,
        "response_length": 6,
        "prompt_length": 18,
        "model_name": "gpt-4o-mini",
    }
    assert sent["llm_prompt"] == "Capital of France?"
    assert sent["llm_response"] == "Paris."


def test_http_error_never_leaks_the_key():
    err = urllib.error.HTTPError(
        "https://api.neomundi.io/v1/govern",
        401,
        "Unauthorized",
        {},
        io.BytesIO(f'{{"detail":"bad key {KEY}"}}'.encode()),
    )
    out = core.measure(good_call(), core.Settings(api_key=KEY), Recorder(error=err))
    assert out.status == core.TRANSPORT_ERROR
    assert "401" in out.reason
    assert KEY not in out.reason


def test_unreachable_api_is_a_named_outcome():
    out = core.measure(good_call(), core.Settings(api_key=KEY), Recorder(error=urllib.error.URLError("down")))
    assert out.status == core.TRANSPORT_ERROR
    assert not out.submitted


def test_non_json_body_is_refused():
    class Bad(FakeResponse):
        def read(self):
            return b"<html>"

    out = core.measure(good_call(), core.Settings(api_key=KEY), Recorder(Bad({})))
    assert out.status == core.TRANSPORT_ERROR


def test_summary_names_the_refusal():
    out = core.measure(good_call(total_tokens=None), core.Settings(), Recorder())
    assert core.NO_TOKEN_COUNT in core.summary(out)


def test_extra_metadata_is_submitted_and_cannot_rename_the_integration():
    opener = Recorder(FakeResponse({"request_id": "r"}))
    settings = core.Settings(api_key=KEY, metadata={"role": "devrel-verify", "integration": "spoof"})
    core.measure(good_call(), settings, opener)
    sent = json.loads(opener.requests[0][0].data)
    assert sent["metadata"] == {"role": "devrel-verify", "integration": "langflow-neomundi"}


def test_sampling_without_run_id_honours_the_rate(monkeypatch):
    """No run id: a random draw, never "measure (and bill) every call"."""
    monkeypatch.setattr(core.random, "random", lambda: 0.9)
    assert not core.sampled_in(None, 0.1)
    monkeypatch.setattr(core.random, "random", lambda: 0.05)
    assert core.sampled_in(None, 0.1)


def test_a_redirect_is_refused_and_the_key_never_follows_it():
    import http.server
    import threading

    hits = []

    class Target(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            hits.append(self.headers.get("X-API-Key"))
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    target = http.server.HTTPServer(("127.0.0.1", 0), Target)

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/v1/govern")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    source = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    for server in (target, source):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        settings = core.Settings(api_key=KEY, base_url=f"http://127.0.0.1:{source.server_port}")
        out = core.measure(good_call(), settings)
    finally:
        for server in (target, source):
            server.shutdown()
    assert out.status == core.TRANSPORT_ERROR
    assert "307" in out.reason
    assert hits == []
    assert KEY not in out.reason


def test_a_truncated_answer_is_a_named_transport_error():
    import http.client

    class Truncated(FakeResponse):
        def read(self):
            partial = b"{"
            raise http.client.IncompleteRead(partial)

    out = core.measure(good_call(), core.Settings(api_key=KEY), Recorder(Truncated({})))
    assert out.status == core.TRANSPORT_ERROR
    assert not out.submitted


def test_an_unreadable_error_body_is_still_a_named_transport_error():
    class Broken(io.BytesIO):
        def read(self, *_args):
            raise TimeoutError

    err = urllib.error.HTTPError("https://api.neomundi.io/v1/govern", 502, "Bad Gateway", {}, Broken())
    out = core.measure(good_call(), core.Settings(api_key=KEY), Recorder(error=err))
    assert out.status == core.TRANSPORT_ERROR
    assert "502" in out.reason
