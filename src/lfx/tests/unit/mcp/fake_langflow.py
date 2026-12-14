"""In-memory stand-in for ``LangflowClient`` used by the workflow tool tests.

Each test registers the responses it needs per (method, path); every request
is recorded so a test can assert on paths, bodies and headers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lfx.mcp.client import LangflowAPIError


@dataclass
class Request:
    method: str
    path: str
    json: Any = None
    params: dict[str, Any] | None = None
    headers: dict[str, str] | None = None
    files: list[Any] | None = None
    data: dict[str, Any] | None = None


@dataclass
class FakeLangflow:
    responses: dict[tuple[str, str], Any] = field(default_factory=dict)
    requests: list[Request] = field(default_factory=list)
    events: list[tuple[str, str]] = field(default_factory=list)

    def on(self, method: str, path: str, response: Any) -> FakeLangflow:
        self.responses[(method, path)] = response
        return self

    def _answer(self, request: Request) -> Any:
        self.requests.append(request)
        response = self.responses.get((request.method, request.path))
        if response is None:
            msg = f"{request.method} {request.path} failed (404)"
            raise LangflowAPIError(msg, status_code=404, detail="Not found")
        if isinstance(response, LangflowAPIError):
            raise response
        return response(request) if callable(response) else response

    def sent(self, method: str, path: str) -> list[Request]:
        return [r for r in self.requests if r.method == method and r.path == path]

    async def get(self, path: str, *, headers: dict[str, str] | None = None, **kwargs: Any) -> Any:
        return self._answer(Request("GET", path, params=kwargs.get("params"), headers=headers))

    async def post(
        self,
        path: str,
        json_data: Any = None,
        timeout: float = 30.0,
        *,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        del timeout
        return self._answer(Request("POST", path, json=json_data, params=kwargs.get("params"), headers=headers))

    async def patch(self, path: str, json_data: Any = None, *, headers: dict[str, str] | None = None, **_: Any) -> Any:
        return self._answer(Request("PATCH", path, json=json_data, headers=headers))

    async def delete(self, path: str, **_: Any) -> Any:
        return self._answer(Request("DELETE", path))

    async def post_files(
        self, path: str, files: list[Any], data: dict[str, Any] | None = None, timeout: float = 120.0
    ) -> Any:
        del timeout
        return self._answer(Request("POST", path, files=files, data=data))

    async def get_bytes(self, path: str, *, max_bytes: int) -> tuple[bytes, str, bool]:
        body, content_type = self._answer(Request("GET", path, params={"max_bytes": max_bytes}))
        return body[:max_bytes], content_type, len(body) > max_bytes

    async def post_event(self, flow_id: str, event_type: str, summary: str = "") -> None:
        del summary
        self.events.append((flow_id, event_type))

    async def aclose(self) -> None:
        return None


def api_error(status: int, detail: str = "boom") -> LangflowAPIError:
    return LangflowAPIError(f"request failed ({status})", status_code=status, detail=detail)
