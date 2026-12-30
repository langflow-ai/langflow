from collections.abc import Sequence
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from lfx.log.logger import logger
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from langflow.services.auth.cookies import auth_cookie_name
from langflow.services.deps import get_settings_service


class MaxFileSizeException(HTTPException):
    def __init__(self, detail: str = "File size is larger than the maximum file size {}MB"):
        super().__init__(status_code=413, detail=detail)


# Adapted from https://github.com/steinnes/content-size-limit-asgi/blob/master/content_size_limit_asgi/middleware.py#L26
class ContentSizeLimitMiddleware:
    """Content size limiting middleware for ASGI applications.

    Args:
      app (ASGI application): ASGI application
      max_content_size (optional): the maximum content size allowed in bytes, None for no limit
      exception_cls (optional): the class of exception to raise (ContentSizeExceeded is the default)
    """

    def __init__(
        self,
        app,
    ):
        self.app = app
        self.logger = logger

    @staticmethod
    def receive_wrapper(receive):
        received = 0

        async def inner():
            max_file_size_upload = get_settings_service().settings.max_file_size_upload
            nonlocal received
            message = await receive()
            if message["type"] != "http.request" or max_file_size_upload is None:
                return message
            body_len = len(message.get("body", b""))
            received += body_len
            if received > max_file_size_upload * 1024 * 1024:
                # max_content_size is in bytes, convert to MB
                received_in_mb = round(received / (1024 * 1024), 3)
                msg = (
                    f"Content size limit exceeded. Maximum allowed is {max_file_size_upload}MB"
                    f" and got {received_in_mb}MB."
                )
                raise MaxFileSizeException(msg)
            return message

        return inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        wrapper = self.receive_wrapper(receive)
        await self.app(scope, wrapper, send)


class CookieOriginMiddleware:
    """Require a trusted browser origin for writes that carry authentication cookies."""

    def __init__(self, app: ASGIApp, *, trusted_origins: Sequence[str]) -> None:
        self.app = app
        self.trusted_origins = frozenset(trusted_origins) - {"*", "null", ""}

    @staticmethod
    def _has_session(request: Request) -> bool:
        if not request.cookies:
            return False
        if any(
            request.cookies.get(auth_cookie_name(name, request)) for name in ("access_token_lf", "refresh_token_lf")
        ):
            return True
        auth = get_settings_service().auth_settings
        cookie_name = auth.EXTERNAL_AUTH_TOKEN_COOKIE
        return bool(auth.EXTERNAL_AUTH_ENABLED and cookie_name and request.cookies.get(cookie_name))

    def _trusted(self, request: Request) -> bool:
        site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin")
        if origin in {"null", ""}:
            return False
        # Browsers set this header before a development or reverse proxy rewrites Host.
        if site == "same-origin":
            return True
        if origin is None and (referer := request.headers.get("referer")):
            try:
                source = urlsplit(referer)
            except ValueError:
                return False
            origin = f"{source.scheme}://{source.netloc}"

        if origin in self.trusted_origins:
            return True
        if site is not None:
            return False
        # Non-browser clients may provide no browser metadata at all.
        if origin is None:
            return True
        scheme = request.url.scheme
        host = request.url.netloc.lower().removesuffix(":443" if scheme == "https" else ":80")
        return origin.lower() == f"{scheme}://{host}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            request = Request(scope)
            if self._has_session(request) and not self._trusted(request):
                response = JSONResponse(
                    {"detail": "Untrusted origin for a cookie-authenticated request."}, status_code=403
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
