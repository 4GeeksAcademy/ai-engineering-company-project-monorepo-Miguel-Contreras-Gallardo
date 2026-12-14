"""Framework-agnostic TrackFlow agent boundary for LangGraph/tool integrations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agents.guardrails import (
    GuardrailDecision,
    InputKind,
    StructuredGuardrailLogger,
    build_prompt,
    can_write_memory,
    classify_input,
    validate_output,
)


class TrackFlowAgent:
    """Apply input, output, and memory guards around an injected model callable."""

    def __init__(
        self,
        model: Callable[[str], str],
        *,
        memory_writer: Callable[[str], None] | None = None,
        observer: StructuredGuardrailLogger | None = None,
    ) -> None:
        self.model = model
        self.memory_writer = memory_writer
        self.observer = observer or StructuredGuardrailLogger()

    def respond(
        self,
        user_input: str,
        *,
        external_context: list[dict[str, Any]] | str = "",
    ) -> str:
        decision = classify_input(user_input, observer=self.observer)
        if not decision.allowed:
            return decision.response or "Consulta rechazada."
        if decision.kind is InputKind.SMALL_TALK:
            return validate_output(
                decision.response or "",
                input_kind=decision.kind,
                observer=self.observer,
            )

        answer = validate_output(
            self.model(build_prompt(user_input, external_context)),
            input_kind=decision.kind,
            observer=self.observer,
        )
        if self.memory_writer and can_write_memory(decision, observer=self.observer):
            self.memory_writer(user_input)
        return answer

    def guardrail_summary(self) -> dict[str, dict[str, int]]:
        return self.observer.summary()

    def classify(self, user_input: str) -> GuardrailDecision:
        return classify_input(user_input, observer=self.observer)
