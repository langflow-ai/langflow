"""Perplexity Search API component: ranked web results with snippets."""

import httpx
from lfx.custom.custom_component.component import Component
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import DropdownInput, IntInput, MessageTextInput, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.template.field.base import Output

SEARCH_URL = "https://api.perplexity.ai/search"
REQUEST_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_RESULTS = 10
MIN_RESULTS = 1
MAX_RESULTS = 20
MAX_DOMAIN_FILTERS = 200
SEARCH_TYPES = ["web", "fast"]
RECENCY_FILTERS = ["hour", "day", "week", "month", "year"]
INTEGRATION_HEADERS = {
    "X-Pplx-Integration": "langflow",
    "User-Agent": "langflow-perplexity-bundle",
}
REDACTED = "[REDACTED]"
INVALID_KEY_FORMAT_MESSAGE = "The API key contains an invalid character. Copy the key again from the API Console."
INVALID_MAX_RESULTS_MESSAGE = f"Enter an integer from {MIN_RESULTS} to {MAX_RESULTS} for Max Results."
INVALID_INPUT_MESSAGE = (
    "Perplexity Search could not build the request. "
    "Enter plain text in the Search Query, Search Type, Domain Filter, and Recency Filter inputs."
)
UNEXPECTED_RESPONSE_MESSAGE = (
    "Perplexity Search API returned an unexpected response. "
    "Retry the request. Contact Perplexity API support if the problem continues."
)


class _FixedMessageError(ValueError):
    """Only use fixed messages that the component can show to users and write to the log."""


class PerplexitySearchComponent(Component):
    display_name = "Perplexity Search"
    description = "Search the web with the Perplexity Search API and return ranked results with snippets."
    documentation = "https://docs.perplexity.ai/docs/search/quickstart"
    icon = "Perplexity"
    name = "PerplexitySearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Perplexity API Key",
            info="Your Perplexity API key. Create one at https://console.perplexity.ai/project/keys.",
            required=True,
        ),
        MessageTextInput(
            name="query",
            display_name="Search Query",
            info="The search query to send to the Perplexity Search API.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_results",
            display_name="Max Results",
            info=f"Number of results to return, from {MIN_RESULTS} to {MAX_RESULTS}.",
            value=DEFAULT_MAX_RESULTS,
            range_spec=RangeSpec(min=MIN_RESULTS, max=MAX_RESULTS, step=1, step_type="int"),
            advanced=True,
        ),
        DropdownInput(
            name="search_type",
            display_name="Search Type",
            info="'web' runs standard web search. Choose 'fast' for lower latency.",
            options=SEARCH_TYPES,
            value="web",
            advanced=True,
        ),
        MessageTextInput(
            name="search_domain_filter",
            display_name="Domain Filter",
            info=(
                f"Comma-separated list of up to {MAX_DOMAIN_FILTERS} domains or URLs to restrict results to, "
                "for example 'wikipedia.org, arxiv.org'. Use at most 253 characters per entry. "
                "Prefix an entry with '-' to exclude it. One list can include and exclude entries."
            ),
            advanced=True,
        ),
        DropdownInput(
            name="search_recency_filter",
            display_name="Recency Filter",
            info="Only return results published within this window. Leave empty for no restriction.",
            options=RECENCY_FILTERS,
            value=None,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Results", name="results", method="perplexity_search"),
    ]

    def _build_payload(self) -> dict:
        if not isinstance(self.query, str | None) or not isinstance(self.search_domain_filter, str | None):
            raise _FixedMessageError(INVALID_INPUT_MESSAGE)

        query = (self.query or "").strip()
        if not query:
            msg = "Search Query is required."
            raise _FixedMessageError(msg)

        try:
            requested = DEFAULT_MAX_RESULTS if self.max_results is None else int(self.max_results)
        except (TypeError, ValueError, OverflowError):
            # The int() message repeats the submitted value.
            raise _FixedMessageError(INVALID_MAX_RESULTS_MESSAGE) from None
        max_results = max(MIN_RESULTS, min(MAX_RESULTS, requested))

        payload: dict = {
            "query": query,
            "max_results": max_results,
            "search_type": self.search_type or "web",
        }

        domains = [d.strip() for d in (self.search_domain_filter or "").split(",") if d.strip()]
        if domains:
            if len(domains) > MAX_DOMAIN_FILTERS:
                msg = f"Domain Filter accepts at most {MAX_DOMAIN_FILTERS} entries."
                raise _FixedMessageError(msg)
            payload["search_domain_filter"] = domains

        if self.search_recency_filter:
            payload["search_recency_filter"] = self.search_recency_filter

        return payload

    def _api_key_value(self) -> str:
        """Return the configured API key with surrounding whitespace removed."""
        return str(self.api_key or "").strip()

    def _redact(self, message: str) -> str:
        """Replace exact raw and whitespace-trimmed key values before logging or returning an error."""
        raw = str(self.api_key or "")
        for secret in (raw, raw.strip()):
            if secret:
                message = message.replace(secret, REDACTED)
        return message

    @staticmethod
    def _format_http_error(exc: httpx.HTTPStatusError) -> str:
        """Map an HTTP error to a fixed message. The response body is never forwarded."""
        status = exc.response.status_code
        if status == httpx.codes.UNAUTHORIZED:
            return "Perplexity Search API rejected the API key (HTTP 401). Check the Perplexity API Key input."
        if status in (httpx.codes.BAD_REQUEST, httpx.codes.UNPROCESSABLE_ENTITY):
            return (
                f"Perplexity Search API rejected the request parameters (HTTP {status}). "
                "Check the query, max results, domain filter, and recency filter inputs."
            )
        if status == httpx.codes.TOO_MANY_REQUESTS:
            return "Perplexity Search API rate limit reached (HTTP 429). Retry later."
        if httpx.codes.is_server_error(status):
            return f"Perplexity Search API server error (HTTP {status}). Retry later."
        return f"Perplexity Search API returned HTTP {status}. Check your API access and request inputs."

    def _error_result(self, error_message: str) -> list[Data]:
        error_message = self._redact(error_message)
        logger.error(error_message)
        return [Data(data={"error": error_message, "text": error_message})]

    def _search(self) -> dict:
        """POST the search request and return the decoded JSON body."""
        api_key = self._api_key_value()
        if not api_key:
            msg = "Perplexity API Key is required."
            raise _FixedMessageError(msg)
        if not api_key.isascii():
            # httpx cannot encode this header value, and its codec message describes the key.
            raise _FixedMessageError(INVALID_KEY_FORMAT_MESSAGE)

        payload = self._build_payload()
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            **INTEGRATION_HEADERS,
        }

        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = client.post(SEARCH_URL, json=payload, headers=headers)

        response.raise_for_status()
        try:
            body = response.json()
        except ValueError:
            # The body is not JSON. The parser message is not forwarded.
            raise _FixedMessageError(UNEXPECTED_RESPONSE_MESSAGE) from None
        if not isinstance(body, dict) or not isinstance(body.get("results"), list | None):
            raise _FixedMessageError(UNEXPECTED_RESPONSE_MESSAGE)
        return body

    def fetch_content(self) -> list[Data]:
        """Call the Perplexity Search API and return one Data record per result."""
        try:
            body = self._search()
        except httpx.TimeoutException:
            return self._error_result(
                f"Perplexity Search API request timed out after {REQUEST_TIMEOUT_SECONDS:.0f} seconds. "
                "Retry the request."
            )
        except httpx.HTTPStatusError as exc:
            return self._error_result(self._format_http_error(exc))
        except httpx.LocalProtocolError:
            # h11 echoes the offending header value (the key) in the exception text, so do not surface it.
            return self._error_result(INVALID_KEY_FORMAT_MESSAGE)
        except httpx.RequestError as exc:
            return self._error_result(
                f"Perplexity Search API request failed ({type(exc).__name__}). Check your network connection and retry."
            )
        except _FixedMessageError as exc:
            return self._error_result(str(exc))
        except (ValueError, TypeError):
            # httpx could not encode an input value. The encoder message is not forwarded.
            return self._error_result(INVALID_INPUT_MESSAGE)

        data_results = [
            Data(
                data={
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": item.get("snippet", ""),
                    "date": item.get("date"),
                    "last_updated": item.get("last_updated"),
                    "text": item.get("snippet", ""),
                },
            )
            for item in body.get("results") or []
            if isinstance(item, dict)
        ]

        self.status = data_results
        return data_results

    def perplexity_search(self) -> DataFrame:
        return DataFrame(self.fetch_content())
