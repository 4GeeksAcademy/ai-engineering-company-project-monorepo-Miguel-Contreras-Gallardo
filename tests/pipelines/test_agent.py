import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

API_ROOT = Path(__file__).parents[2] / "services" / "api"
sys.path.insert(0, str(API_ROOT))
os.environ.setdefault("DATABASE_URL", "sqlite://")

from app.db.database import Base as IncidentBase  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.audit_log import IncidentAuditLog  # noqa: E402,F401
from app.models.incident import Incident  # noqa: E402,F401
from app.routers import incidents  # noqa: E402
from services.agent import graph
from services.agent import tools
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


@pytest.fixture()
def incident_client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    IncidentBase.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db():
        with session_factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[incidents.get_db] = override_db
    with TestClient(app) as client:
        yield client
    IncidentBase.metadata.drop_all(engine)
    engine.dispose()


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


def test_eval_ticket_question_uses_real_incident_router_without_rag(
    monkeypatch,
    incident_client,
):
    created = incident_client.post(
        "/api/v1/incidents",
        json={
            "title": "Sensor sin lectura",
            "description": "El sensor del almacén dejó de reportar lecturas.",
            "channel": "sistema",
            "category": "almacen",
            "priority": "alta",
            "incident_type": "incidencia",
            "created_by": "eval@test.local",
        },
    )
    assert created.status_code == 201
    ticket_id = created.json()["id"]

    class TestClientAdapter:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, **kwargs):
            from urllib.parse import urlsplit

            return incident_client.get(urlsplit(url).path, **kwargs)

    monkeypatch.setattr(
        tools.httpx,
        "Client",
        lambda **_kwargs: TestClientAdapter(),
    )
    monkeypatch.setattr(
        graph,
        "retrieve",
        lambda question: pytest.fail("ticket lookup must not call RAG"),
    )

    execution = graph.run_agent(f"¿Cuál es el estado del ticket {ticket_id}?")

    assert nodes(execution) == [
        "receive_question",
        "tool_incidents",
        "generate",
    ]
    assert "reported" in execution["answer"]


def test_eval_knowledge_question_uses_rag_without_tools(monkeypatch):
    monkeypatch.setattr(graph, "query_incidents", lambda request: pytest.fail())
    monkeypatch.setattr(graph, "query_articles", lambda request: pytest.fail())
    monkeypatch.setattr(
        graph,
        "retrieve",
        lambda question: [
            {
                "source_document": "trackflow-BRIEFING.es",
                "text": "Thomas es el CEO de TrackFlow.",
            }
        ],
    )
    monkeypatch.setattr(
        graph,
        "generate_answer",
        lambda question, context: context[0]["text"],
    )

    execution = graph.run_agent("¿Quién es el CEO de TrackFlow?")

    assert nodes(execution) == ["receive_question", "retrieve", "generate"]
    assert execution["answer"] == "Thomas es el CEO de TrackFlow."


def test_eval_incident_timeout_uses_honest_fallback(monkeypatch):
    monkeypatch.setenv("TRACKFLOW_INCIDENTS_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(
        graph,
        "retrieve",
        lambda question: pytest.fail("incident fallback must not call RAG"),
    )

    execution = graph.run_agent("¿Cuál es el estado de mi ticket?")

    assert nodes(execution) == [
        "receive_question",
        "tool_incidents",
        "generate",
    ]
    assert execution["answer"] == (
        "No pude confirmar el estado de ese ticket ahora mismo."
    )
