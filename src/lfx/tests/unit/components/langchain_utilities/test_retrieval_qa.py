"""Retrieval QA runs the real RetrievalQA chain and returns the answer with its sources."""

from __future__ import annotations

import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.language_models.fake import FakeListLLM
from langchain_core.vectorstores import InMemoryVectorStore
from lfx.components.langchain_utilities.retrieval_qa import RetrievalQAComponent


def _component(*, documents: list[str], return_source_documents: bool) -> RetrievalQAComponent:
    store = InMemoryVectorStore(DeterministicFakeEmbedding(size=8))
    if documents:
        store.add_texts(documents)
    component = RetrievalQAComponent()
    component.set_attributes(
        {
            "llm": FakeListLLM(responses=["the answer"]),
            "retriever": store.as_retriever(),
            "input_value": "question?",
            "return_source_documents": return_source_documents,
        }
    )
    return component


def test_should_append_sources_when_return_source_documents_is_set():
    result = _component(documents=["source text"], return_source_documents=True).invoke_chain()

    assert result.startswith("the answer")
    assert "source text" in result


def test_should_return_only_the_answer_when_sources_are_not_requested():
    component = _component(documents=["source text"], return_source_documents=False)

    assert component.invoke_chain() == "the answer"
    assert len(component.status["source_documents"]) == 1


@pytest.mark.parametrize("return_source_documents", [True, False])
def test_should_return_the_answer_when_retriever_finds_nothing(return_source_documents):
    result = _component(documents=[], return_source_documents=return_source_documents).invoke_chain()

    assert result == "the answer"
