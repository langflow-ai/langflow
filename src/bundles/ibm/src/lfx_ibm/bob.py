"""Chat Completions client for the IBM Bob inference gateway."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from lfx_ibm.bob_provider import BOB_BASE_URL, bob_auth_headers

if TYPE_CHECKING:
    from collections.abc import Generator

    from langchain_core.language_models.chat_models import LangSmithParams


class _BobAuth(httpx.Auth):
    """Apply only Bob's credentials to a request for the fixed chat endpoint."""

    requires_request_body = True

    def __init__(self, key: SecretStr) -> None:
        self.headers = httpx.Headers(bob_auth_headers(key))

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if request.method != "POST" or request.url != httpx.URL(f"{BOB_BASE_URL}/chat/completions"):
            msg = "IBM Bob only supports its Chat Completions endpoint."
            raise ValueError(msg)
        response_mode = request.headers.get("X-Stainless-Raw-Response")
        # The OpenAI SDK can pick up organization, project, and arbitrary headers
        # from the host environment. Build Bob's headers at the transport boundary.
        request.headers = httpx.Headers(
            {
                "Host": request.url.netloc.decode("ascii"),
                "Content-Type": "application/json",
                "Content-Length": str(len(request.content)),
                "Accept": "application/json, text/event-stream",
                **self.headers,
            }
        )
        # The SDK checks this request flag again when parsing the response.
        if response_mode in ("true", "stream"):
            request.headers["X-Stainless-Raw-Response"] = response_mode
        yield request


class ChatIBMBob(ChatOpenAI):
    """Run Langflow chat and tool calls with an IBM Bob inference key."""

    def __init__(
        self,
        *,
        api_key: SecretStr | str,
        model: str = "premium",
        streaming: bool = True,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> None:
        if model != "premium":
            msg = "IBM Bob supports the premium model."
            raise ValueError(msg)
        key = SecretStr(api_key) if isinstance(api_key, str) else api_key
        auth = _BobAuth(key)
        # Langflow constructs a model for each run. Release sockets as requests
        # complete and let HTTPX honor the operator's standard proxy and CA settings.
        limits = httpx.Limits(max_keepalive_connections=0)
        super().__init__(
            api_key=key,
            model=model,
            base_url=BOB_BASE_URL,
            streaming=streaming,
            temperature=temperature,
            max_completion_tokens=max_tokens,
            use_responses_api=False,
            openai_proxy=None,
            http_client=httpx.Client(auth=auth, follow_redirects=False, limits=limits),
            http_async_client=httpx.AsyncClient(auth=auth, follow_redirects=False, limits=limits),
        )
        self.openai_organization = None

    @classmethod
    def is_lc_serializable(cls) -> bool:
        # LangChain's built-in loader has no constructor for this bundle class.
        return False

    @property
    def lc_secrets(self) -> dict[str, str]:
        return {"openai_api_key": "BOB_API_KEY"}  # pragma: allowlist secret

    def _get_ls_params(self, stop: list[str] | None = None, **kwargs: Any) -> LangSmithParams:
        params = super()._get_ls_params(stop=stop, **kwargs)
        params["ls_provider"] = "ibm-bob"
        return params
