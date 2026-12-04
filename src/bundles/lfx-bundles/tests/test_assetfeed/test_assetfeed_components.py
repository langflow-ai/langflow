"""Unit tests for the AssetFeed components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoints, headers, payloads and error handling of the client.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from langchain_core.documents import Document
from lfx.custom.custom_component.component import Component
from lfx.schema.data import Data
from lfx_bundles.assetfeed.assetfeed_ai_detector import AssetFeedAIDetectorComponent
from lfx_bundles.assetfeed.assetfeed_common import AI_DETECTOR_URL, MODELS_BASE_URL, AssetFeedAPIError
from lfx_bundles.assetfeed.assetfeed_embeddings import AssetFeedEmbeddings, AssetFeedEmbeddingsComponent
from lfx_bundles.assetfeed.assetfeed_ocr import MAX_IMAGE_BYTES, AssetFeedOCRComponent
from lfx_bundles.assetfeed.assetfeed_rerank import AssetFeedRerankComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-assetfeed-api-key-placeholder"  # pragma: allowlist secret

ALL_COMPONENTS = [
    AssetFeedEmbeddingsComponent,
    AssetFeedRerankComponent,
    AssetFeedOCRComponent,
    AssetFeedAIDetectorComponent,
]


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("POST", MODELS_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _make(component_class: type[Component], **values) -> Any:
    component = component_class()
    component.set(**{"api_key": API_KEY, **values})
    return component


def _embedding_body(count: int, *, reverse: bool = False) -> dict[str, Any]:
    data = [{"object": "embedding", "index": i, "embedding": [float(i), 0.5]} for i in range(count)]
    return {"object": "list", "data": list(reversed(data)) if reverse else data}


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "AssetFeed"
    assert component.documentation.startswith("https://assetfeed.com")
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is True


@pytest.mark.unit
class TestAssetFeedEmbeddings:
    def test_documents_are_embedded_as_documents(self) -> None:
        embeddings = _make(AssetFeedEmbeddingsComponent).build_embeddings()
        with patch("httpx.Client.request", return_value=_response(json_body=_embedding_body(2))) as request:
            vectors = embeddings.embed_documents(["first", "second"])

        method, url = request.call_args.args
        assert method == "POST"
        assert url == f"{MODELS_BASE_URL}/embeddings"
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert request.call_args.kwargs["json"] == {
            "model": "assetfeed/assetfeed-embed-v1",
            "input": ["first", "second"],
            "dimensions": 1024,
            "input_type": "document",
        }
        assert vectors == [[0.0, 0.5], [1.0, 0.5]]

    def test_query_is_embedded_as_query(self) -> None:
        embeddings = _make(AssetFeedEmbeddingsComponent, dimensions="256").build_embeddings()
        with patch("httpx.Client.request", return_value=_response(json_body=_embedding_body(1))) as request:
            vector = embeddings.embed_query("what moved bitcoin")

        payload = request.call_args.kwargs["json"]
        assert payload["input"] == ["what moved bitcoin"]
        assert payload["input_type"] == "query"
        assert payload["dimensions"] == 256
        assert vector == [0.0, 0.5]

    def test_inputs_are_sent_in_batches_of_64(self) -> None:
        embeddings = AssetFeedEmbeddings(api_key=API_KEY)
        responses = [_response(json_body=_embedding_body(64)), _response(json_body=_embedding_body(1))]
        with patch("httpx.Client.request", side_effect=responses) as request:
            vectors = embeddings.embed_documents([f"text {i}" for i in range(65)])

        assert [len(call.kwargs["json"]["input"]) for call in request.call_args_list] == [64, 1]
        assert len(vectors) == 65

    def test_vectors_follow_the_response_index(self) -> None:
        embeddings = AssetFeedEmbeddings(api_key=API_KEY)
        with patch("httpx.Client.request", return_value=_response(json_body=_embedding_body(3, reverse=True))):
            vectors = embeddings.embed_documents(["a", "b", "c"])

        assert [vector[0] for vector in vectors] == [0.0, 1.0, 2.0]

    def test_count_mismatch_raises(self) -> None:
        embeddings = AssetFeedEmbeddings(api_key=API_KEY)
        with (
            patch("httpx.Client.request", return_value=_response(json_body=_embedding_body(1))),
            pytest.raises(AssetFeedAPIError, match="1 embeddings for 2 inputs"),
        ):
            embeddings.embed_documents(["a", "b"])

    def test_missing_api_key_raises_before_any_request(self) -> None:
        with patch("httpx.Client.request") as request, pytest.raises(ValueError, match="Enter an AssetFeed API key"):
            _make(AssetFeedEmbeddingsComponent, api_key="  ").build_embeddings()

        request.assert_not_called()

    def test_api_key_is_not_in_repr(self) -> None:
        assert API_KEY not in repr(AssetFeedEmbeddings(api_key=API_KEY))

    def test_rejected_key_error_is_redacted(self) -> None:
        body = {"error": {"message": f"Invalid key {API_KEY}"}}
        embeddings = AssetFeedEmbeddings(api_key=API_KEY)
        with (
            patch("httpx.Client.request", return_value=_response(401, json_body=body)),
            pytest.raises(AssetFeedAPIError) as excinfo,
        ):
            embeddings.embed_query("hello")

        assert "rejected the API key (401)" in str(excinfo.value)
        assert API_KEY not in str(excinfo.value)


@pytest.mark.unit
class TestAssetFeedRerank:
    DOCUMENTS = [
        Document(page_content="Bitcoin fell 5%.", metadata={"id": 1}),
        Document(page_content="Weather is sunny.", metadata={"id": 2}),
        Document(page_content="ETF outflows hit BTC.", metadata={"id": 3}),
    ]

    def test_rerank_sends_cohere_style_payload_and_orders_results(self) -> None:
        compressor = _make(AssetFeedRerankComponent, top_n=10).build_compressor()
        body = {"results": [{"index": 2, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.7}]}
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            ranked = compressor.compress_documents(self.DOCUMENTS, "why did bitcoin drop")

        method, url = request.call_args.args
        assert (method, url) == ("POST", f"{MODELS_BASE_URL}/rerank")
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert request.call_args.kwargs["json"] == {
            "model": "assetfeed/assetfeed-rerank-v1",
            "query": "why did bitcoin drop",
            "documents": ["Bitcoin fell 5%.", "Weather is sunny.", "ETF outflows hit BTC."],
            "top_n": 3,
        }
        assert [doc.metadata["id"] for doc in ranked] == [3, 1]
        assert ranked[0].metadata["relevance_score"] == 0.9

    def test_out_of_range_indexes_are_skipped(self) -> None:
        compressor = _make(AssetFeedRerankComponent).build_compressor()
        body = {"results": [{"index": 7, "relevance_score": 0.9}, {"index": 1, "relevance_score": 0.2}]}
        with patch("httpx.Client.request", return_value=_response(json_body=body)):
            ranked = compressor.compress_documents(self.DOCUMENTS, "q")

        assert [doc.metadata["id"] for doc in ranked] == [2]

    def test_more_than_100_documents_raise_before_request(self) -> None:
        compressor = _make(AssetFeedRerankComponent).build_compressor()
        documents = [Document(page_content=str(i)) for i in range(101)]
        with patch("httpx.Client.request") as request, pytest.raises(AssetFeedAPIError, match="up to 100"):
            compressor.compress_documents(documents, "q")

        request.assert_not_called()

    def test_component_reranks_search_results(self) -> None:
        component = _make(
            AssetFeedRerankComponent,
            search_query="bitcoin",
            search_results=[Data(text="Bitcoin fell 5%."), Data(text="Weather is sunny.")],
            top_n=1,
        )
        body = {"results": [{"index": 0, "relevance_score": 0.8}]}
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            data = asyncio.run(component.compress_documents())

        assert request.call_args.kwargs["json"]["top_n"] == 1
        assert [item.text for item in data] == ["Bitcoin fell 5%."]

    def test_missing_api_key_raises(self) -> None:
        with pytest.raises(ValueError, match="Enter an AssetFeed API key"):
            _make(AssetFeedRerankComponent, api_key="").build_compressor()


@pytest.mark.unit
class TestAssetFeedOCR:
    OCR_BODY = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "BTC $97,000 #bitcoin"}}]}

    def test_image_urls_are_sent_as_image_parts(self) -> None:
        component = _make(AssetFeedOCRComponent, image_urls="https://example.com/a.png,\nhttps://example.com/b.jpg")
        with patch("httpx.Client.request", return_value=_response(json_body=self.OCR_BODY)) as request:
            message = component.extract_text()

        method, url = request.call_args.args
        assert (method, url) == ("POST", f"{MODELS_BASE_URL}/chat/completions")
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert request.call_args.kwargs["json"] == {
            "model": "assetfeed/assetfeed-ocr-v1",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
                        {"type": "image_url", "image_url": {"url": "https://example.com/b.jpg"}},
                    ],
                }
            ],
        }
        assert message.text == "BTC $97,000 #bitcoin"

    def test_commas_inside_a_url_query_stay_in_the_url(self) -> None:
        url = "https://example.com/a.png?w=100,200&fit=crop"
        component = _make(AssetFeedOCRComponent, image_urls=url)
        with patch("httpx.Client.request", return_value=_response(json_body=self.OCR_BODY)) as request:
            component.extract_text()

        content = request.call_args.kwargs["json"]["messages"][0]["content"]
        assert [part["image_url"]["url"] for part in content] == [url]

    def test_comma_separated_pair_on_one_line_is_split(self) -> None:
        component = _make(AssetFeedOCRComponent, image_urls="https://example.com/a.png, https://example.com/b.jpg")
        with patch("httpx.Client.request", return_value=_response(json_body=self.OCR_BODY)) as request:
            component.extract_text()

        content = request.call_args.kwargs["json"]["messages"][0]["content"]
        assert [part["image_url"]["url"] for part in content] == [
            "https://example.com/a.png",
            "https://example.com/b.jpg",
        ]

    def test_storage_key_is_read_through_the_storage_service(self) -> None:
        component = _make(AssetFeedOCRComponent, image_files=["flow-1/chart.png"])
        with (
            patch("lfx_bundles.assetfeed.assetfeed_ocr.get_file_size_async", AsyncMock(return_value=12)) as size,
            patch("lfx_bundles.assetfeed.assetfeed_ocr.read_file_bytes", AsyncMock(return_value=b"png-bytes")) as read,
            patch("httpx.Client.request", return_value=_response(json_body=self.OCR_BODY)) as request,
        ):
            component.extract_text()

        size.assert_awaited_once_with("flow-1/chart.png")
        read.assert_awaited_once_with("flow-1/chart.png")
        part = request.call_args.kwargs["json"]["messages"][0]["content"][0]
        assert part["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(b"png-bytes").decode()

    def test_uploaded_file_is_sent_as_data_url(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("LANGFLOW_RESTRICT_LOCAL_FILE_ACCESS", "false")
        image = tmp_path / "chart.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        component = _make(AssetFeedOCRComponent, image_files=[str(image)])
        with patch("httpx.Client.request", return_value=_response(json_body=self.OCR_BODY)) as request:
            component.extract_text()

        part = request.call_args.kwargs["json"]["messages"][0]["content"][0]
        expected = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
        assert part == {"type": "image_url", "image_url": {"url": expected}}

    def test_more_than_8_images_raise_before_request(self) -> None:
        urls = ",".join(f"https://example.com/{i}.png" for i in range(9))
        with patch("httpx.Client.request") as request, pytest.raises(ValueError, match="up to 8 images"):
            _make(AssetFeedOCRComponent, image_urls=urls).extract_text()

        request.assert_not_called()

    def test_oversized_file_raises_before_request(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("LANGFLOW_RESTRICT_LOCAL_FILE_ACCESS", "false")
        image = tmp_path / "big.png"
        with image.open("wb") as handle:
            handle.truncate(MAX_IMAGE_BYTES + 1)
        with patch("httpx.Client.request") as request, pytest.raises(ValueError, match="larger than 15 MB"):
            _make(AssetFeedOCRComponent, image_files=[str(image)]).extract_text()

        request.assert_not_called()

    def test_unsupported_file_type_raises_before_request(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("LANGFLOW_RESTRICT_LOCAL_FILE_ACCESS", "false")
        image = tmp_path / "scan.bmp"
        image.write_bytes(b"BM")
        with patch("httpx.Client.request") as request, pytest.raises(ValueError, match="PNG, JPEG, WebP or GIF"):
            _make(AssetFeedOCRComponent, image_files=[str(image)]).extract_text()

        request.assert_not_called()

    @pytest.mark.parametrize("url", ["ftp://example.com/a.png", "not a url", "file:///etc/passwd"])
    def test_non_http_urls_are_rejected(self, url: str) -> None:
        with patch("httpx.Client.request") as request, pytest.raises(ValueError, match="http\\(s\\) image URL"):
            _make(AssetFeedOCRComponent, image_urls=url).extract_text()

        request.assert_not_called()

    def test_no_images_raise(self) -> None:
        with pytest.raises(ValueError, match="at least one image"):
            _make(AssetFeedOCRComponent).extract_text()

    def test_response_without_text_raises(self) -> None:
        with (
            patch("httpx.Client.request", return_value=_response(json_body={"choices": []})),
            pytest.raises(ValueError, match="without text"),
        ):
            _make(AssetFeedOCRComponent, image_urls="https://example.com/a.png").extract_text()


@pytest.mark.unit
class TestAssetFeedAIDetector:
    TEXT = "word " * 60

    def test_detector_posts_text_and_returns_scores(self) -> None:
        body = {
            "success": True,
            "data": {
                "status": "ok",
                "words": 60,
                "ai_fraction": 0.72,
                "unsure_fraction": 0.05,
                "verdict": "AI",
                "hidden_chars": [],
                "windows": [
                    {"paragraphs": [0, 1], "words": 60, "p_vanguard": 0.9, "score": 0.85, "verdict": "AI"},
                ],
                "detector_version": "v3",
                "uuid": None,
                "url": None,
            },
            "credits": {"charged": 1, "credits_remaining": 99},
        }
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            data = _make(AssetFeedAIDetectorComponent, text=self.TEXT).detect_ai_text()

        method, url = request.call_args.args
        assert (method, url) == ("POST", AI_DETECTOR_URL)
        assert url == "https://api.assetfeed.com/api/v1/ai-detector/checks"
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert request.call_args.kwargs["json"] == {"text": self.TEXT}
        assert data.data["ai_fraction"] == 0.72
        assert data.data["verdict"] == "AI"
        assert data.data["segments"] == [{"paragraphs": [0, 1], "words": 60, "score": 0.85, "verdict": "AI"}]
        assert data.text == "AI-written share: 72%. Verdict: AI."

    @pytest.mark.parametrize(
        ("status", "message"),
        [("too_short", "at least 50 words"), ("unsupported_language", "English text only")],
    )
    def test_unscored_status_is_returned_as_error(self, status: str, message: str) -> None:
        body = {"success": True, "data": {"status": status, "words": 12}}
        with patch("httpx.Client.request", return_value=_response(json_body=body)):
            data = _make(AssetFeedAIDetectorComponent, text="Too short.").detect_ai_text()

        assert message in data.data["error"]
        assert data.data["status"] == status

    def test_empty_text_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _make(AssetFeedAIDetectorComponent, text="   ").detect_ai_text()

        request.assert_not_called()
        assert data.data["error"] == "Enter text to check."

    def test_insufficient_credits_error_is_returned(self) -> None:
        body = {
            "success": False,
            "error": {"code": "insufficient_credits", "message": "Not enough credits for this check."},
        }
        with patch("httpx.Client.request", return_value=_response(402, json_body=body)):
            data = _make(AssetFeedAIDetectorComponent, text=self.TEXT).detect_ai_text()

        assert data.data["error"] == "Not enough AssetFeed credits (402): Not enough credits for this check."

    def test_transport_error_is_returned_and_key_is_redacted(self) -> None:
        error = httpx.ConnectError(f"failed with {API_KEY}")
        with patch("httpx.Client.request", side_effect=error):
            data = _make(AssetFeedAIDetectorComponent, text=self.TEXT).detect_ai_text()

        assert "Could not reach the AssetFeed API" in data.data["error"]
        assert API_KEY not in data.data["error"]

    def test_non_json_body_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(text="<html>")):
            data = _make(AssetFeedAIDetectorComponent, text=self.TEXT).detect_ai_text()

        assert data.data["error"] == "AssetFeed API returned a response that is not JSON."
