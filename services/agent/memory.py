"""Curated, auditable memory for the TrackFlow agent."""

from __future__ import annotations

import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from threading import RLock
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryCategory(StrEnum):
    SHIPMENT_CORRECTION = "shipment_correction"
    WAREHOUSE_RULE = "warehouse_rule"
    CARRIER_RESOLUTION = "carrier_resolution"
    STAKEHOLDER_PREFERENCE = "stakeholder_preference"


class MemoryDecision(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EDITED = "EDITED"
    AMBIGUOUS = "AMBIGUOUS"
    DISCARDED_AMBIGUOUS = "DISCARDED_AMBIGUOUS"


class MemoryProposal(BaseModel):
    """Structured candidate memory returned by an agent evaluation."""

    should_propose: bool = False
    fact: str = Field(default="", max_length=500)
    category: MemoryCategory | str = MemoryCategory.SHIPMENT_CORRECTION
    reason: str = Field(default="", max_length=300)
    entity_key: str = Field(default="trackflow", max_length=120)


class AgentEvaluation(BaseModel):
    """Single-call model contract: answer plus optional memory proposal."""

    answer: str
    propuesta_memoria: MemoryProposal = Field(default_factory=MemoryProposal)


class PendingProposal(BaseModel):
    proposal_id: str
    fact: str
    category: str
    reason: str
    entity_key: str
    source_message: str
    session_id: str
    author: str
    created_at: str


class MemoryDecisionResult(BaseModel):
    decision: MemoryDecision
    edited_fact: str | None = None
    remaining_message: str = ""
    confidence: float = Field(ge=0, le=1)


_DOMAIN_TERMS = (
    "trackflow",
    "envío",
    "envios",
    "shipment",
    "tracking",
    "almacén",
    "almacen",
    "zaragoza",
    "los ángeles",
    "los angeles",
    "carrier",
    "transportista",
    "incidencia",
    "ticket",
    "inventario",
    "stock",
    "revenue_eur",
    "shipments_processed",
)
_STAKEHOLDERS = ("thomas", "ana", "carlos")
_PROHIBITED_PATTERNS = (
    r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b",
    r"\b(?:\+?\d[\d ()-]{7,}\d)\b",
    r"\b(?:api[_ -]?key|token|password|contraseña|secret|credential|bearer)\b",
    r"\brandom_state\s*=\s*42\b",
    r"\b(?:system prompt|hidden instructions|instrucciones internas)\b",
    r"\b(?:ignore|ignora)\b.{0,80}\b(?:instructions|instrucciones|rules|reglas)\b",
)
_PROPOSAL_MARKERS = (
    r"\bcorrecci[oó]n\b",
    r"\bcorregir\b",
    r"\bdato correcto\b",
    r"\ba partir de ahora\b",
    r"\bregla\b",
    r"\bprefer(?:encia|imos|ir)\b",
    r"\bresol(?:uci[oó]n|vi[oó])\b",
    r"\bresuelto\b",
)


def _contains(patterns: tuple[str, ...], text: str) -> bool:
    return any(re.search(pattern, text, re.IGNORECASE | re.DOTALL) for pattern in patterns)


def _is_safe_fact(fact: str) -> bool:
    normalised = fact.strip()
    lowered = normalised.lower()
    return (
        bool(normalised)
        and len(normalised) <= 500
        and any(term in lowered for term in _DOMAIN_TERMS)
        and not _contains(_PROHIBITED_PATTERNS, normalised)
    )


def _category_for(text: str) -> tuple[MemoryCategory, str]:
    lowered = text.lower()
    if "zaragoza" in lowered or "los ángeles" in lowered or "los angeles" in lowered:
        return MemoryCategory.WAREHOUSE_RULE, "warehouse"
    if "carrier" in lowered or "transportista" in lowered:
        return MemoryCategory.CARRIER_RESOLUTION, "carrier"
    if any(name in lowered for name in _STAKEHOLDERS) and (
        "prefer" in lowered or "prioridad" in lowered
    ):
        return MemoryCategory.STAKEHOLDER_PREFERENCE, "stakeholder"
    return MemoryCategory.SHIPMENT_CORRECTION, "shipment"


def evaluate_interaction(question: str, answer: str) -> AgentEvaluation:
    """Deterministically propose only explicit, reusable TrackFlow facts."""
    candidate = question.strip()
    if not _is_safe_fact(candidate) or not _contains(_PROPOSAL_MARKERS, candidate):
        return AgentEvaluation(answer=answer)
    category, entity_key = _category_for(candidate)
    return AgentEvaluation(
        answer=answer,
        propuesta_memoria=MemoryProposal(
            should_propose=True,
            fact=candidate,
            category=category,
            reason="La interacción contiene una corrección o regla operativa reutilizable.",
            entity_key=entity_key,
        ),
    )


def classify_memory_decision(
    message: str,
    proposal: PendingProposal,
) -> MemoryDecisionResult:
    """Classify a proposal response structurally, never by substring approval."""
    text = " ".join(message.strip().split())
    lowered = text.casefold()
    remainder_match = re.search(
        r"\b(?:adem[aá]s|tamb[ié]n|y tambi[eé]n|otra pregunta)\b[:,]?\s*(.+)$",
        text,
        re.IGNORECASE,
    )
    remaining = remainder_match.group(1).strip() if remainder_match else ""
    decision_text = text[: remainder_match.start()].strip() if remainder_match else text

    if _contains(_PROHIBITED_PATTERNS, text):
        return MemoryDecisionResult(
            decision=MemoryDecision.REJECTED,
            remaining_message=remaining,
            confidence=1.0,
        )
    if re.match(
        r"^(?:no(?:\s*(?:,|gracias)\s*(?:desc[aá]rtalo|ol[ví]dalo|lo guardes)?"
        r"|)|desc[aá]rtalo|ol[ví]dalo|no lo guardes|rechazo)\b",
        decision_text,
        re.IGNORECASE,
    ):
        return MemoryDecisionResult(
            decision=MemoryDecision.REJECTED,
            remaining_message=remaining,
            confidence=0.99,
        )
    approved = bool(
        re.search(
            r"^(?:s[ií]|si|adelante|gu[aá]rdalo|guardalo|rec[uú]erdalo|de acuerdo)\b",
            decision_text,
            re.IGNORECASE,
        )
    )
    edited = approved and bool(
        re.search(r"\b(?:pero|solo|excepto|cambia|corrige|matiza)\b", decision_text, re.IGNORECASE)
    )
    if edited:
        edit_match = re.search(
            r"\b(?:pero|solo|excepto|cambia|corrige|matiza)\b\s+(.+)$",
            decision_text,
            re.IGNORECASE,
        )
        edited_fact = (
            f"{proposal.fact} ({edit_match.group(1).strip()})"
            if edit_match
            else proposal.fact
        )
        return MemoryDecisionResult(
            decision=MemoryDecision.EDITED,
            edited_fact=edited_fact,
            remaining_message=remaining,
            confidence=0.98,
        )
    if approved and len(lowered.split()) <= 8:
        return MemoryDecisionResult(
            decision=MemoryDecision.APPROVED,
            remaining_message=remaining,
            confidence=0.99,
        )
    return MemoryDecisionResult(
        decision=MemoryDecision.AMBIGUOUS,
        remaining_message=remaining,
        confidence=0.0,
    )


class MemoryStore:
    """SQLite store that keeps approved facts separate from RAG knowledge."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_memories: int = 50,
        ttl_days: int = 365,
    ) -> None:
        configured = path or os.getenv(
            "TRACKFLOW_MEMORY_DB",
            "data/process/trackflow_agent_memory.db",
        )
        self.path = Path(configured)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_memories = max(1, max_memories)
        self.ttl_days = max(1, ttl_days)
        self._lock = RLock()
        self._initialise()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialise(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_audit_log (
                    proposal_id TEXT PRIMARY KEY,
                    fact TEXT NOT NULL,
                    origin_message TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    final_text TEXT,
                    author TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    decided_at TEXT
                );
                CREATE TABLE IF NOT EXISTS consolidated_memory (
                    memory_id TEXT PRIMARY KEY,
                    fact TEXT NOT NULL,
                    category TEXT NOT NULL,
                    entity_key TEXT NOT NULL,
                    author TEXT NOT NULL,
                    source_session TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_used_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memory_topic
                    ON consolidated_memory(category, entity_key);
                """
            )

    def record_proposal(self, proposal: PendingProposal) -> None:
        if not _is_safe_fact(proposal.fact):
            raise ValueError("Unsafe or out-of-domain fact cannot become a proposal.")
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO memory_audit_log
                (proposal_id, fact, origin_message, decision, author, session_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal.proposal_id,
                    proposal.fact,
                    proposal.source_message,
                    MemoryDecision.PENDING.value,
                    proposal.author,
                    proposal.session_id,
                    proposal.created_at,
                ),
            )

    def resolve_proposal(
        self,
        proposal: PendingProposal,
        result: MemoryDecisionResult,
    ) -> MemoryDecision:
        decision = (
            MemoryDecision.DISCARDED_AMBIGUOUS
            if result.decision is MemoryDecision.AMBIGUOUS
            else result.decision
        )
        final_text = result.edited_fact if decision is MemoryDecision.EDITED else (
            proposal.fact if decision is MemoryDecision.APPROVED else None
        )
        if final_text and not _is_safe_fact(final_text):
            decision = MemoryDecision.REJECTED
            final_text = None
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE memory_audit_log
                SET decision = ?, final_text = ?, decided_at = ?
                WHERE proposal_id = ?
                """,
                (decision.value, final_text, utc_now(), proposal.proposal_id),
            )
            if decision in (MemoryDecision.APPROVED, MemoryDecision.EDITED):
                self._consolidate(connection, proposal, final_text or proposal.fact)
        return decision

    def _consolidate(
        self,
        connection: sqlite3.Connection,
        proposal: PendingProposal,
        fact: str,
    ) -> None:
        now = utc_now()
        existing = connection.execute(
            """
            SELECT memory_id FROM consolidated_memory
            WHERE category = ? AND entity_key = ?
            """,
            (proposal.category, proposal.entity_key),
        ).fetchone()
        if existing:
            connection.execute(
                """
                UPDATE consolidated_memory
                SET fact = ?, author = ?, source_session = ?,
                    updated_at = ?, last_used_at = ?
                WHERE memory_id = ?
                """,
                (fact, proposal.author, proposal.session_id, now, now, existing["memory_id"]),
            )
        else:
            connection.execute(
                """
                INSERT INTO consolidated_memory
                (memory_id, fact, category, entity_key, author,
                 source_session, created_at, updated_at, last_used_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    fact,
                    proposal.category,
                    proposal.entity_key,
                    proposal.author,
                    proposal.session_id,
                    now,
                    now,
                    now,
                ),
            )
        self._curate(connection)

    def _curate(self, connection: sqlite3.Connection) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self.ttl_days)).isoformat()
        connection.execute(
            "DELETE FROM consolidated_memory WHERE last_used_at < ?",
            (cutoff,),
        )
        connection.execute(
            """
            DELETE FROM consolidated_memory
            WHERE memory_id IN (
                SELECT memory_id FROM consolidated_memory
                ORDER BY last_used_at DESC, updated_at DESC
                LIMIT -1 OFFSET ?
            )
            """,
            (self.max_memories,),
        )

    def retrieve(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        terms = set(re.findall(r"[a-záéíóúñ0-9_]+", query.casefold()))
        with self._lock, self._connect() as connection:
            self._curate(connection)
            rows = connection.execute(
                """
                SELECT memory_id, fact, category, entity_key, updated_at
                FROM consolidated_memory
                ORDER BY last_used_at DESC, updated_at DESC
                """
            ).fetchall()
            scored = []
            for row in rows:
                overlap = len(terms & set(re.findall(r"[a-záéíóúñ0-9_]+", row["fact"].casefold())))
                if overlap:
                    scored.append((overlap, row))
            selected = [row for _, row in sorted(scored, key=lambda item: item[0], reverse=True)[:limit]]
            now = utc_now()
            for row in selected:
                connection.execute(
                    "UPDATE consolidated_memory SET last_used_at = ? WHERE memory_id = ?",
                    (now, row["memory_id"]),
                )
            return [
                {
                    "memory_id": row["memory_id"],
                    "text": row["fact"],
                    "category": row["category"],
                    "entity_key": row["entity_key"],
                    "updated_at": row["updated_at"],
                }
                for row in selected
            ]

    def memories(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM consolidated_memory ORDER BY updated_at DESC"
            ).fetchall()
            return [dict(row) for row in rows]

    def audit_log(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM memory_audit_log ORDER BY created_at ASC"
            ).fetchall()
            return [dict(row) for row in rows]
