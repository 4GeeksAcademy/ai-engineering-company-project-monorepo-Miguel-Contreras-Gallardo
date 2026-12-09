import re
from pathlib import Path
from typing import Any

import pytest

from services.agent import graph
from services.rag.chunking import load_corpus


@pytest.fixture(scope="module")
def traces() -> dict[str, dict[str, Any]]:
    original_retrieve = graph.retrieve

    graph.retrieve = lambda question: []
    try:
        return {
            "empty": graph.run_agent(""),
            "unknown": graph.run_agent("desconocida"),
        }
    finally:
        graph.retrieve = original_retrieve


def nodes(trace: dict[str, Any]) -> list[str]:
    return [event["node"] for event in trace["trace"]]


def test_eval_retrieval_precedes_generation(monkeypatch):
    briefing_chunk = next(
        chunk
        for chunk in load_corpus(Path("docs/company-knowledge-base"))
        if chunk.source_document == "trackflow-BRIEFING.es"
    )
    monkeypatch.setattr(
        graph,
        "retrieve",
        lambda question: [{
            "source_document": briefing_chunk.source_document,
            "section": briefing_chunk.section,
            "text": briefing_chunk.text,
        }],
    )
    monkeypatch.setattr(
        graph,
        "generate_answer",
        lambda question, context: context[0]["text"],
    )
    execution = graph.run_agent("¿Qué periodo cubre el dataset?")
    assert nodes(execution) == ["receive_question", "retrieve", "generate"]
    assert execution["trace"][1]["output"]["context_count"] == 1


def test_eval_empty_question_ends_with_clear_error(traces):
    execution = traces["empty"]
    assert nodes(execution) == ["receive_question", "error"]
    assert "no puede estar vacía" in execution["answer"]


def test_eval_no_context_avoids_generation(traces):
    execution = traces["unknown"]
    assert nodes(execution) == ["receive_question", "retrieve", "no_context"]
    assert execution["answer"] == graph.NO_CONTEXT_ANSWER


def test_eval_answer_is_grounded_in_real_briefing_chunks(monkeypatch):
    briefing_chunks = [
        {
            "source_document": chunk.source_document,
            "section": chunk.section,
            "text": chunk.text,
        }
        for chunk in load_corpus(Path("docs/company-knowledge-base"))
        if chunk.source_document == "trackflow-BRIEFING.es"
    ]

    def local_retrieve(question: str) -> list[dict[str, Any]]:
        terms = set(re.findall(r"[a-záéíóúñ0-9/]+", question.lower()))
        ranked = sorted(
            briefing_chunks,
            key=lambda chunk: len(
                terms
                & set(re.findall(r"[a-záéíóúñ0-9/]+", chunk["text"].lower()))
            ),
            reverse=True,
        )
        return ranked[:5]

    monkeypatch.setattr(graph, "retrieve", local_retrieve)
    monkeypatch.setattr(
        graph,
        "generate_answer",
        lambda question, context: "\n\n".join(
            chunk["text"] for chunk in context
        ),
    )
    execution = graph.run_agent(
        "¿Quién es el CEO de TrackFlow y qué proporción de volumen mueve "
        "Los Ángeles frente a Zaragoza?"
    )
    retrieve_output = next(
        event["output"]
        for event in execution["trace"]
        if event["node"] == "retrieve"
    )

    assert "trackflow-BRIEFING.es" in retrieve_output["source_documents"]
    assert "Thomas" in execution["answer"]
    assert "60/40" in execution["answer"]
