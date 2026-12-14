"""Export real Part 2 ticket-tool and RAG traces.

Run with the project's environment:

    .venv/bin/python scripts/export_part2_traces.py

The ticket run uses the real incidents router against an in-memory SQLite
database through TestClient. The RAG run uses local ranking and generation
over the real company-knowledge-base chunks, so it needs no Qdrant or API key.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPOSITORY_ROOT / "services" / "api"
sys.path.insert(0, str(API_ROOT))
os.environ.setdefault("DATABASE_URL", "sqlite://")

from app.db.database import Base as IncidentBase  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.audit_log import IncidentAuditLog  # noqa: E402,F401
from app.models.incident import Incident  # noqa: E402,F401
from app.routers import incidents  # noqa: E402
from services.agent import graph, tools  # noqa: E402
from services.rag.chunking import load_corpus  # noqa: E402


class TestClientAdapter:
    """Expose the TestClient call through the HTTP client shape used by tools."""

    def __init__(self, client: TestClient):
        self.client = client

    def __enter__(self) -> TestClientAdapter:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def get(self, url: str, **kwargs: object):
        return self.client.get(urlsplit(url).path, **kwargs)


def export_trace(path: Path, execution: dict[str, object]) -> None:
    path.write_text(
        json.dumps(execution, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


def configure_local_rag() -> tuple[object, object]:
    """Use the same real corpus and local ranking strategy as the eval."""
    briefing_chunks = [
        {
            "source_document": chunk.source_document,
            "section": chunk.section,
            "text": chunk.text,
        }
        for chunk in load_corpus(REPOSITORY_ROOT / "docs/company-knowledge-base")
        if chunk.source_document == "trackflow-BRIEFING.es"
    ]

    def local_retrieve(question: str) -> list[dict[str, str]]:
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

    def local_generate(
        _question: str,
        context: list[dict[str, str]],
    ) -> str:
        return "\n\n".join(chunk["text"] for chunk in context)

    original_retrieve = graph.retrieve
    original_generate = graph.generate_answer
    graph.retrieve = local_retrieve
    graph.generate_answer = local_generate
    return original_retrieve, original_generate


def main() -> None:
    artifacts_dir = REPOSITORY_ROOT / "artifacts"
    artifacts_dir.mkdir(exist_ok=True)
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
    original_http_client = tools.httpx.Client
    original_retrieve = graph.retrieve
    original_generate = graph.generate_answer

    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/v1/incidents",
                json={
                    "title": "Sensor sin lectura",
                    "description": (
                        "El sensor del almacén dejó de reportar lecturas."
                    ),
                    "channel": "sistema",
                    "category": "almacen",
                    "priority": "alta",
                    "incident_type": "incidencia",
                    "created_by": "part2-trace@test.local",
                },
            )
            created.raise_for_status()
            ticket_id = created.json()["id"]

            tools.httpx.Client = lambda **_kwargs: TestClientAdapter(client)
            ticket_execution = graph.run_agent(
                f"¿Cuál es el estado del ticket {ticket_id}?"
            )
            export_trace(
                artifacts_dir / "langgraph-trace-tickets.json",
                ticket_execution,
            )

        tools.httpx.Client = original_http_client
        original_retrieve, original_generate = configure_local_rag()
        rag_execution = graph.run_agent(
            "¿Quién es el CEO de TrackFlow y qué proporción de volumen "
            "mueve Los Ángeles frente a Zaragoza?"
        )
        export_trace(
            artifacts_dir / "langgraph-trace-rag.json",
            rag_execution,
        )
    finally:
        tools.httpx.Client = original_http_client
        graph.retrieve = original_retrieve
        graph.generate_answer = original_generate
        IncidentBase.metadata.drop_all(engine)
        engine.dispose()

    print("Exported Part 2 ticket and RAG traces.")


if __name__ == "__main__":
    main()
