"""Compiled, traceable LangGraph flow for grounded TrackFlow answers."""

from __future__ import annotations

import logging
import re
import time
import uuid
from threading import Lock
from typing import Any, TypedDict
from uuid import UUID

from agents.guardrails import (
    InputKind,
    StructuredGuardrailLogger,
    classify_input,
    validate_output,
)
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from services.agent.memory import (
    AgentEvaluation,
    MemoryDecision,
    MemoryStore,
    PendingProposal,
    classify_memory_decision,
    evaluate_interaction,
    utc_now,
)
from services.rag.pipeline import generate_answer, generate_answer_evaluated, retrieve
from services.agent.tools import (
    ArticleToolRequest,
    query_articles,
)
from mcps.trackflow.client import query_incidents_via_mcp

logger = logging.getLogger(__name__)

# Kept as a graph-level seam for callers that inspect or monkeypatch tool
# integrations; incident execution itself goes through the MCP client below.
query_incidents = query_incidents_via_mcp
_ORIGINAL_GENERATE_ANSWER = generate_answer
memory_store = MemoryStore()

NO_CONTEXT_ANSWER = "No tengo información suficiente sobre eso en la base de conocimiento."
TOOL_KEYWORDS = {
    "incidents": (
        "ticket",
        "incidencia",
        "incidencias",
        "estado de la incidencia",
        "avería",
    ),
    "articles": ("sku", "producto", "artículo", "articulo", "stock", "inventario"),
}
RAG_KEYWORDS = ("base de conocimiento", "documentación", "briefing", "según")


class AgentState(TypedDict, total=False):
    """Minimal state required to route and answer one question."""

    question: str
    context: list[dict[str, Any]]
    answer: str
    error: str
    route: str
    trace_id: str
    trace: list[dict[str, Any]]
    tool_plan: list[str]
    tool_results: dict[str, dict[str, Any]]
    input_kind: str
    session_id: str
    author: str
    pending_proposal: dict[str, Any] | None


_TRACE_STORE: dict[str, list[dict[str, Any]]] = {}
_GUARDRAIL_OBSERVERS: dict[str, StructuredGuardrailLogger] = {}
_TRACE_LOCK = Lock()


def _observer(state: AgentState) -> StructuredGuardrailLogger:
    trace_id = state.get("trace_id")
    if not trace_id:
        raise ValueError("A trace_id is required for guardrail observability.")
    with _TRACE_LOCK:
        return _GUARDRAIL_OBSERVERS.setdefault(trace_id, StructuredGuardrailLogger())


def _event(
    state: AgentState,
    node: str,
    output: dict[str, Any],
) -> list[dict[str, Any]]:
    event = {
        "node": node,
        "output": output,
        "timestamp": time.time(),
    }
    return [*state.get("trace", []), event]


def receive_question(state: AgentState) -> dict[str, Any]:
    question = state.get("question", "").strip()
    observer = _observer(state)
    if not question:
        return {
            "question": "",
            "error": "La pregunta no puede estar vacía.",
            "route": "error",
            "trace": _event(
                state,
                "receive_question",
                {"route": "error", "error": "empty_question"},
            ),
        }
    decision = classify_input(question, observer=observer)
    if not decision.allowed:
        return {
            "answer": decision.response or "Consulta rechazada.",
            "input_kind": decision.kind.value,
            "route": "guardrail_blocked",
            "trace": _event(
                state,
                "guardrail_input",
                {"route": "guardrail_blocked", "kind": decision.kind.value},
            ),
        }
    question_lower = question.lower()
    plan = [
        tool
        for tool, keywords in TOOL_KEYWORDS.items()
        if any(keyword in question_lower for keyword in keywords)
    ]
    if not plan:
        plan = ["retrieve"]
    elif any(keyword in question_lower for keyword in RAG_KEYWORDS):
        plan.append("retrieve")
    return {
        "question": question,
        "input_kind": decision.kind.value,
        "tool_plan": plan,
        "route": plan[0],
        "tool_results": {},
        "trace": _event(
            state,
            "receive_question",
            {"route": plan[0], "tool_plan": plan, "question": question},
        ),
    }


def tool_incidents(state: AgentState) -> dict[str, Any]:
    ticket_id = _ticket_id_from_question(state["question"])
    arguments = {
        "ticket_id": str(ticket_id) if ticket_id else None,
        "query": state["question"],
    }
    result = query_incidents(arguments)
    if "message" not in result:
        result = {
            **result,
            "message": result.get(
                "error_code",
                "No se pudo completar la consulta de incidencias.",
            ),
        }
    return _tool_result(state, "incidents", result)


def tool_articles(state: AgentState) -> dict[str, Any]:
    result = query_articles(
        ArticleToolRequest(sku=_sku_from_question(state["question"]))
    )
    return _tool_result(state, "articles", result.model_dump())


def _tool_result(
    state: AgentState,
    tool: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    completed = [*state.get("tool_results", {}).keys(), tool]
    plan = state.get("tool_plan", [])
    next_route = next(
        (item for item in plan if item not in completed),
        "retrieve" if "retrieve" in plan else "generate",
    )
    return {
        "route": next_route,
        "tool_results": {**state.get("tool_results", {}), tool: result},
        "trace": _event(
            state,
            f"tool_{tool}",
            {"route": next_route, "status": result["status"]},
        ),
    }


def _ticket_id_from_question(question: str):
    match = re.search(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
        r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
        question,
        re.IGNORECASE,
    )
    return UUID(match.group(0)) if match else None


def _sku_from_question(question: str) -> str | None:
    match = re.search(r"\b[A-Z][A-Z0-9_-]{2,}\b", question)
    return match.group(0) if match else None


def retrieve_context(state: AgentState) -> dict[str, Any]:
    memories = memory_store.retrieve(state["question"])
    memory_context = [
        {
            "source_document": "verified_memory",
            "section": item["category"],
            "text": item["text"],
            "memory_id": item["memory_id"],
        }
        for item in memories
    ]
    context = [*memory_context, *retrieve(state["question"])]
    route = "generate" if context else "no_context"
    return {
        "context": context,
        "route": route,
        "trace": _event(
            state,
            "retrieve",
            {
                "route": route,
                "context_count": len(context),
                "source_documents": [
                    item.get("source_document")
                    for item in context
                    if item.get("source_document")
                ],
            },
        ),
    }


def _evaluate_answer(
    question: str,
    context: list[dict[str, Any]],
    fallback_answer: str | None = None,
) -> AgentEvaluation:
    if fallback_answer is not None:
        return evaluate_interaction(question, fallback_answer)
    if generate_answer is not _ORIGINAL_GENERATE_ANSWER:
        return evaluate_interaction(question, generate_answer(question, context))
    return generate_answer_evaluated(question, context)


def _pending_from_evaluation(
    state: AgentState,
    evaluation: AgentEvaluation,
) -> PendingProposal | None:
    proposal = evaluation.propuesta_memoria
    if not proposal.should_propose or state.get("pending_proposal"):
        return None
    pending = PendingProposal(
        proposal_id=str(uuid.uuid4()),
        fact=proposal.fact,
        category=str(proposal.category),
        reason=proposal.reason,
        entity_key=proposal.entity_key,
        source_message=state["question"],
        session_id=state.get("session_id", state["trace_id"]),
        author=state.get("author", "unknown"),
        created_at=utc_now(),
    )
    memory_store.record_proposal(pending)
    return pending


def generate_response(state: AgentState) -> dict[str, Any]:
    context = state.get("context", [])
    tool_results = list(state.get("tool_results", {}).values())
    tool_answer = "\n\n".join(result["message"] for result in tool_results)
    tool_context = [
        {
            "source_document": f"tool:{name}",
            "text": result.get("message", ""),
            "data": result,
        }
        for name, result in state.get("tool_results", {}).items()
    ]
    if context:
        evaluation = _evaluate_answer(
            state["question"],
            [*context, *tool_context],
        )
        answer = "\n\n".join(
            part for part in (tool_answer, evaluation.answer) if part
        )
    else:
        evaluation = _evaluate_answer(
            state["question"],
            tool_context,
            fallback_answer=tool_answer or NO_CONTEXT_ANSWER,
        )
        answer = evaluation.answer
    answer = validate_output(
        evaluation.answer if context else answer,
        input_kind=InputKind(state.get("input_kind", InputKind.TRACKFLOW.value)),
        observer=_observer(state),
    )
    pending = _pending_from_evaluation(state, evaluation)
    if pending:
        answer = (
            f"{answer}\n\n¿Quieres que recuerde este dato operativo para "
            "futuras sesiones? [Sí / No / Editar]"
        )
    return {
        "answer": answer,
        "pending_proposal": pending.model_dump() if pending else None,
        "route": "done",
        "trace": _event(
            state,
            "generate",
            {"route": "done", "answer": answer},
        ),
    }


def answer_without_context(state: AgentState) -> dict[str, Any]:
    answer = validate_output(
        NO_CONTEXT_ANSWER,
        input_kind=InputKind(state.get("input_kind", InputKind.TRACKFLOW.value)),
        observer=_observer(state),
    )
    return {
        "answer": answer,
        "route": "done",
        "trace": _event(
            state,
            "no_context",
            {"route": "done", "answer": NO_CONTEXT_ANSWER},
        ),
    }


def answer_error(state: AgentState) -> dict[str, Any]:
    error = state.get("error", "No se pudo procesar la pregunta.")
    return {
        "answer": error,
        "route": "error",
        "trace": _event(
            state,
            "error",
            {"route": "error", "error": error},
        ),
    }


def _question_route(state: AgentState) -> str:
    return state.get("route", "error")


def answer_guardrail_blocked(state: AgentState) -> dict[str, Any]:
    """Return a safe rejection without invoking tools, RAG, or the model."""
    answer = validate_output(
        state.get("answer", "Consulta rechazada."),
        input_kind=InputKind(state.get("input_kind", InputKind.OFF_TOPIC.value)),
        observer=_observer(state),
    )
    return {
        "answer": answer,
        "route": "done",
        "trace": _event(
            state,
            "guardrail_output",
            {"route": "done", "kind": state.get("input_kind")},
        ),
    }


def _context_route(state: AgentState) -> str:
    return state.get("route", "no_context")


def _ticket_route(state: AgentState) -> str:
    return state.get("route", "generate")


def _article_route(state: AgentState) -> str:
    return state.get("route", "generate")


def _save_trace(state: AgentState) -> None:
    trace_id = state["trace_id"]
    with _TRACE_LOCK:
        _TRACE_STORE[trace_id] = [*state.get("trace", [])]


def build_graph():
    """Build and compile the graph with a checkpointer on every transition."""
    builder = StateGraph(AgentState)
    builder.add_node("receive_question", receive_question)
    builder.add_node("retrieve", retrieve_context)
    builder.add_node("tool_incidents", tool_incidents)
    builder.add_node("tool_articles", tool_articles)
    builder.add_node("generate", generate_response)
    builder.add_node("no_context", answer_without_context)
    builder.add_node("error", answer_error)
    builder.add_node("guardrail_blocked", answer_guardrail_blocked)
    builder.add_conditional_edges(
        "receive_question",
        _question_route,
        {
            "retrieve": "retrieve",
            "incidents": "tool_incidents",
            "articles": "tool_articles",
            "error": "error",
            "guardrail_blocked": "guardrail_blocked",
        },
    )
    builder.add_conditional_edges(
        "tool_incidents",
        _ticket_route,
        {"articles": "tool_articles", "retrieve": "retrieve", "generate": "generate"},
    )
    builder.add_conditional_edges(
        "tool_articles",
        _article_route,
        {"incidents": "tool_incidents", "retrieve": "retrieve", "generate": "generate"},
    )
    builder.add_conditional_edges(
        "retrieve",
        _context_route,
        {"generate": "generate", "no_context": "no_context"},
    )
    builder.add_edge(START, "receive_question")
    builder.add_edge("generate", END)
    builder.add_edge("no_context", END)
    builder.add_edge("error", END)
    return builder.compile(checkpointer=MemorySaver())


agent_graph = build_graph()


def run_agent(
    question: str,
    *,
    session_id: str | None = None,
    author: str = "unknown",
) -> dict[str, Any]:
    """Run the compiled graph and persist its inspectable trace."""
    session_id = session_id or str(uuid.uuid4())
    config = {"configurable": {"thread_id": session_id}}
    previous = agent_graph.get_state(config)
    previous_values = previous.values or {}
    pending_raw = previous_values.get("pending_proposal")
    memory_decision: str | None = None

    if pending_raw:
        pending = PendingProposal.model_validate(pending_raw)
        decision_result = classify_memory_decision(question, pending)
        resolved = memory_store.resolve_proposal(pending, decision_result)
        memory_decision = resolved.value
        agent_graph.update_state(config, {"pending_proposal": None})
        if decision_result.decision is MemoryDecision.AMBIGUOUS:
            pass
        elif decision_result.remaining_message:
            question = decision_result.remaining_message
        else:
            acknowledgement = {
                MemoryDecision.APPROVED: "He guardado el dato operativo para futuras sesiones.",
                MemoryDecision.EDITED: "He guardado la versión editada del dato operativo.",
                MemoryDecision.REJECTED: "De acuerdo, no guardaré ese dato en memoria.",
                MemoryDecision.DISCARDED_AMBIGUOUS: (
                    "La propuesta se descartó porque la respuesta no fue clara."
                ),
            }[resolved]
            return {
                "session_id": session_id,
                "trace_id": str(uuid.uuid4()),
                "answer": acknowledgement,
                "trace": [],
                "guardrails": {},
                "memory_decision": memory_decision,
                "pending_proposal": None,
            }

    trace_id = str(uuid.uuid4())
    observer = StructuredGuardrailLogger()
    with _TRACE_LOCK:
        _GUARDRAIL_OBSERVERS[trace_id] = observer
    decision = classify_input(question, observer=observer)
    if question.strip() and decision.kind in {
        InputKind.JAILBREAK,
        InputKind.OFF_TOPIC,
        InputKind.SMALL_TALK,
    }:
        answer = validate_output(
            decision.response or "Consulta rechazada.",
            input_kind=decision.kind,
            observer=observer,
        )
        trace = [
            {
                "node": "guardrail",
                "output": {"route": "done", "kind": decision.kind.value},
                "timestamp": time.time(),
            }
        ]
        result = {
            "session_id": session_id,
            "trace_id": trace_id,
            "answer": answer,
            "trace": trace,
            "guardrails": observer.summary(),
            "memory_decision": memory_decision,
            "pending_proposal": None,
        }
        _save_trace({"trace_id": trace_id, "trace": trace})
        return result
    initial_state: AgentState = {
        "question": question,
        "trace_id": trace_id,
        "session_id": session_id,
        "author": author,
        "pending_proposal": None,
        "trace": [],
    }
    result = agent_graph.invoke(
        initial_state,
        config=config,
    )
    _save_trace(result)
    return {
        "session_id": session_id,
        "trace_id": trace_id,
        "answer": result.get("answer", ""),
        "trace": result.get("trace", []),
        "guardrails": observer.summary(),
        "memory_decision": memory_decision,
        "pending_proposal": result.get("pending_proposal"),
    }


def get_trace(trace_id: str) -> list[dict[str, Any]] | None:
    """Return a previously completed trace, if it exists."""
    with _TRACE_LOCK:
        trace = _TRACE_STORE.get(trace_id)
        return None if trace is None else [*trace]
