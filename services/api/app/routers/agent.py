"""HTTP endpoint for the compiled TrackFlow LangGraph agent."""

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from services.agent.graph import get_trace, run_agent

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/agent", tags=["agent"])


class AgentQuestion(BaseModel):
    question: str = Field(max_length=2000)
    session_id: str | None = Field(default=None, max_length=120)
    author: str = Field(default="unknown", max_length=200)


@router.post("/query")
def ask_agent(request: AgentQuestion):
    try:
        return run_agent(
            request.question,
            session_id=request.session_id,
            author=request.author,
        )
    except Exception as exc:
        logger.exception("Agent graph failed")
        raise HTTPException(
            status_code=503,
            detail="No se pudo completar la consulta del agente.",
        ) from exc


@router.get("/traces/{trace_id}")
def read_agent_trace(trace_id: str):
    trace = get_trace(trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="Trace no encontrado.")
    return {"trace_id": trace_id, "trace": trace}
