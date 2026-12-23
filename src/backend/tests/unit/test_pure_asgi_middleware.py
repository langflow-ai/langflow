from __future__ import annotations

import asyncio
from http import HTTPStatus
from typing import TYPE_CHECKING

import anyio
import pytest
from langflow.middleware import (
    FlattenQueryStringMiddleware,
    ForwardedPrefixMiddleware,
    SetLocaleMiddleware,
)
from lfx.services.settings.base import Settings
from starlette.background import BackgroundTask
from starlette.datastructures import State
from starlette.responses import StreamingResponse

if TYPE_CHECKING:
    from starlette.types import Message, Scope


async def unexpected_receive() -> Message:
    pytest.fail("Scope-only middleware must not read the request body")


async def unexpected_send(_message: Message) -> None:
    pytest.fail("Scope-only middleware must not send a response")


def settings_with_root_path(root_path: str) -> Settings:
    settings = Settings()
    settings.root_path = root_path
    return settings


class TestForwardedPrefixMiddleware:
    """Test ForwardedPrefixMiddleware as pure ASGI middleware."""

    async def test_non_http_scope_passthrough(self):
        called = False

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal called
            called = True
            assert scope["type"] == "websocket"

        mw = ForwardedPrefixMiddleware(inner_app, settings=settings_with_root_path("/enabled"))
        scope = {"type": "websocket"}
        await mw(scope, unexpected_receive, unexpected_send)
        assert called

    @pytest.mark.parametrize("prefix", ["/langflow", "/my-prefix", "/tools/langflow/", "/v1.2/~instance_1"])
    async def test_valid_prefix_updates_root_path(self, prefix: str):
        captured_root_path = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_root_path
            captured_root_path = scope.get("root_path")

        mw = ForwardedPrefixMiddleware(inner_app, settings=settings_with_root_path("/enabled"))
        scope = {
            "type": "http",
            "root_path": "/enabled",
            "headers": [(b"x-forwarded-prefix", prefix.encode())],
        }
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_root_path == prefix.rstrip("/")

    async def test_disabled_root_path_ignores_header(self):
        captured_root_path = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_root_path
            captured_root_path = scope.get("root_path")

        mw = ForwardedPrefixMiddleware(inner_app, settings=settings_with_root_path(""))
        scope = {
            "type": "http",
            "root_path": "",
            "headers": [(b"x-forwarded-prefix", b"/proxy-prefix")],
        }
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_root_path == ""

    async def test_missing_header_preserves_root_path(self):
        captured_root_path = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_root_path
            captured_root_path = scope.get("root_path")

        mw = ForwardedPrefixMiddleware(inner_app, settings=settings_with_root_path("/default"))
        scope = {
            "type": "http",
            "root_path": "/default",
            "headers": [(b"accept", b"*/*")],
        }
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_root_path == "/default"


class TestFlattenQueryStringMiddleware:
    """Test FlattenQueryStringMiddleware as pure ASGI middleware."""

    async def test_non_http_scope_passthrough(self):
        called = False

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal called
            called = True
            assert scope["type"] == "lifespan"

        mw = FlattenQueryStringMiddleware(inner_app, verbatim_params=frozenset())
        scope = {"type": "lifespan"}
        await mw(scope, unexpected_receive, unexpected_send)
        assert called

    async def test_empty_query_string_passthrough(self):
        captured_qs = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_qs
            captured_qs = scope.get("query_string")

        mw = FlattenQueryStringMiddleware(inner_app, verbatim_params=frozenset())
        scope = {"type": "http", "query_string": b""}
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_qs == b""

    async def test_comma_separated_values_flattened(self):
        captured_qs = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_qs
            captured_qs = scope.get("query_string")

        mw = FlattenQueryStringMiddleware(inner_app, verbatim_params=frozenset())
        scope = {"type": "http", "query_string": b"tags=alpha,beta,gamma&active=true"}
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_qs == b"tags=alpha&tags=beta&tags=gamma&active=true"

    async def test_verbatim_params_preserved(self):
        captured_qs = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_qs
            captured_qs = scope.get("query_string")

        mw = FlattenQueryStringMiddleware(inner_app, verbatim_params=frozenset({"q", "search"}))
        scope = {"type": "http", "query_string": b"tags=1,2&q=foo,bar&search=alice,bob"}
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_qs == b"tags=1&tags=2&q=foo%2Cbar&search=alice%2Cbob"

    async def test_repeated_existing_keys_preserved(self):
        captured_qs = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_qs
            captured_qs = scope.get("query_string")

        mw = FlattenQueryStringMiddleware(inner_app, verbatim_params=frozenset())
        scope = {"type": "http", "query_string": b"id=1&id=2&id=3,4"}
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_qs == b"id=1&id=2&id=3&id=4"


class TestSetLocaleMiddleware:
    """Test SetLocaleMiddleware as pure ASGI middleware."""

    async def test_non_http_scope_passthrough(self):
        called = False

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal called
            called = True
            assert scope["type"] == "websocket"

        mw = SetLocaleMiddleware(inner_app)
        scope = {"type": "websocket"}
        await mw(scope, unexpected_receive, unexpected_send)
        assert called

    async def test_extract_quality_value_locale(self):
        captured_locale = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_locale
            captured_locale = scope["state"]["locale"]

        mw = SetLocaleMiddleware(inner_app, supported_locales=frozenset({"en", "fr", "es"}))
        scope = {
            "type": "http",
            "headers": [(b"accept-language", b"fr-FR,fr;q=0.9,en;q=0.8")],
        }
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_locale == "fr"

    async def test_preserves_zh_hans(self):
        captured_locale = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_locale
            captured_locale = scope["state"]["locale"]

        mw = SetLocaleMiddleware(inner_app, supported_locales=frozenset({"en", "zh-Hans"}))
        scope = {
            "type": "http",
            "headers": [(b"accept-language", b"zh-Hans-CN,zh;q=0.9")],
        }
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_locale == "zh-Hans"

    async def test_unknown_locale_fallback_to_en(self):
        captured_locale = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_locale
            captured_locale = scope["state"]["locale"]

        mw = SetLocaleMiddleware(inner_app, supported_locales=frozenset({"en", "fr"}))
        scope = {
            "type": "http",
            "headers": [(b"accept-language", b"xx-YY,xx;q=0.9")],
        }
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_locale == "en"

    async def test_missing_accept_language_defaults_to_en(self):
        captured_locale = None

        async def inner_app(scope: Scope, _receive, _send):
            nonlocal captured_locale
            captured_locale = scope["state"]["locale"]

        mw = SetLocaleMiddleware(inner_app, supported_locales=frozenset({"en", "fr"}))
        scope = {"type": "http", "headers": []}
        await mw(scope, unexpected_receive, unexpected_send)
        assert captured_locale == "en"

    @pytest.mark.parametrize("state_type", [dict, State])
    async def test_preserves_existing_state(self, state_type):
        scope_state = state_type({"user_id": 42})

        async def inner_app(scope: Scope, _receive, _send):
            assert scope["state"]["user_id"] == 42
            assert scope["state"]["locale"] == "en"

        mw = SetLocaleMiddleware(inner_app, supported_locales=frozenset({"en"}))
        scope = {"type": "http", "headers": [], "state": scope_state}
        await mw(scope, unexpected_receive, unexpected_send)

    async def test_lazy_supported_locales_loader(self):
        async def inner_app(_scope: Scope, _receive, _send):
            pass

        mw = SetLocaleMiddleware(inner_app)
        assert "en" in mw.supported_locales
        assert "zh-Hans" in mw.supported_locales


class TestMiddlewarePipeline:
    """Test composed ASGI middleware stack."""

    async def test_pipeline_order_and_cooperation(self):
        captured = {}

        async def terminal_app(scope: Scope, _receive, _send):
            captured["root_path"] = scope.get("root_path")
            captured["query_string"] = scope.get("query_string")
            captured["locale"] = scope.get("state", {}).get("locale")

        settings = settings_with_root_path("/proxy")
        app = ForwardedPrefixMiddleware(terminal_app, settings=settings)
        app = FlattenQueryStringMiddleware(app, verbatim_params=frozenset({"q"}))
        app = SetLocaleMiddleware(app, supported_locales=frozenset({"en", "pt"}))

        scope = {
            "type": "http",
            "root_path": "/proxy",
            "headers": [
                (b"x-forwarded-prefix", b"/api/v2"),
                (b"accept-language", b"pt-BR,pt;q=0.9"),
            ],
            "query_string": b"tags=red,blue&q=hello,world",
        }

        await app(scope, unexpected_receive, unexpected_send)

        assert captured["root_path"] == "/api/v2"
        assert captured["query_string"] == b"tags=red&tags=blue&q=hello%2Cworld"
        assert captured["locale"] == "pt"

    async def test_downstream_exception_propagates_cleanly(self):
        class CustomError(Exception):
            pass

        msg = "pipeline failed"

        async def failing_app(_scope: Scope, _receive, _send):
            raise CustomError(msg)

        settings = settings_with_root_path("/proxy")
        app = ForwardedPrefixMiddleware(failing_app, settings=settings)
        app = FlattenQueryStringMiddleware(app, verbatim_params=frozenset())
        app = SetLocaleMiddleware(app, supported_locales=frozenset({"en"}))

        scope = {
            "type": "http",
            "headers": [(b"accept-language", b"en")],
            "query_string": b"foo=bar",
        }

        with pytest.raises(CustomError, match="pipeline failed"):
            await app(scope, unexpected_receive, unexpected_send)


@pytest.mark.parametrize("disconnect", [False, True], ids=["complete", "disconnect"])
async def test_create_app_streams_response(disconnect):
    from langflow.main import create_app

    app = create_app()
    first_chunk_sent = asyncio.Event()
    handler_waiting = asyncio.Event()
    handler_cancelled = False
    background_completed = False
    request_received = False
    messages: list[Message] = []

    async def chunks():
        nonlocal handler_cancelled
        yield b"data: first\n\n"
        if disconnect:
            try:
                handler_waiting.set()
                await anyio.sleep_forever()
            except asyncio.CancelledError:
                handler_cancelled = True
                raise
        yield b"data: second\n\n"

    async def finish():
        nonlocal background_completed
        background_completed = True

    @app.get("/__test_stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(chunks(), media_type="text/event-stream", background=BackgroundTask(finish))

    async def receive() -> Message:
        nonlocal request_received
        if not request_received:
            request_received = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await first_chunk_sent.wait()
        await handler_waiting.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        messages.append(message)
        if disconnect and message["type"] == "http.response.body" and message.get("body"):
            first_chunk_sent.set()

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "GET",
        "path": "/__test_stream",
        "query_string": b"",
        "headers": [],
    }
    # Keep lazy middleware setup outside the deadline for streaming and cancellation.
    app.middleware_stack = app.build_middleware_stack()
    with anyio.fail_after(5):
        await app(scope, receive, send)

    assert messages[0]["type"] == "http.response.start"
    assert messages[0]["status"] == HTTPStatus.OK
    body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    if disconnect:
        assert body == b"data: first\n\n"
        assert handler_cancelled
    else:
        assert body == b"data: first\n\ndata: second\n\n"
        assert background_completed
