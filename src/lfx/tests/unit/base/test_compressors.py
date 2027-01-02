"""Document reranking must not block the flow's event loop."""

import threading
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.documents.compressor import BaseDocumentCompressor
from lfx.base.compressors.model import LCCompressorComponent
from lfx.schema.data import Data
from lfx.template.field.base import Output


class _Reranker(LCCompressorComponent):
    outputs = [Output(name="reranked_documents", display_name="Reranked Documents", method="compress_documents")]


async def test_sync_compressor_runs_off_the_event_loop(monkeypatch):
    loop_thread = threading.get_ident()

    class SyncCompressor(BaseDocumentCompressor):
        def compress_documents(self, documents, query, callbacks=None):
            assert threading.get_ident() != loop_thread
            assert callbacks is None
            assert query == "query"
            return list(reversed(documents))

    component = _Reranker(search_query="query", search_results=[Data(text="first"), Data(text="second", source="doc")])
    monkeypatch.setattr(_Reranker, "build_compressor", SyncCompressor)
    results = await component.compress_documents()

    assert [result.text for result in results] == ["second", "first"]
    assert results[0].data["source"] == "doc"
    assert component.status == results


async def test_async_compressor_failure_is_not_retried_synchronously(monkeypatch):
    compressor = Mock(spec=BaseDocumentCompressor)
    compressor.acompress_documents = AsyncMock(side_effect=TimeoutError("rerank timed out"))
    monkeypatch.setattr(_Reranker, "build_compressor", lambda _self: compressor)
    component = _Reranker(search_query="query", search_results=[Data(text="first")])

    with pytest.raises(TimeoutError, match="rerank timed out"):
        await component.compress_documents_as_dataframe()

    compressor.acompress_documents.assert_awaited_once()
    compressor.compress_documents.assert_not_called()
